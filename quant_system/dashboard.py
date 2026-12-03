"""Streamlit 可视化看板：参数配置 + 一键触发 + 绩效/持仓/归因/风控可视化。

入口：streamlit run app.py  （或 python main.py --dashboard）
"""

from __future__ import annotations

import logging
from typing import Any, Dict

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from .backtest import BacktestEngine, BacktestResult
from .config import Config

log = logging.getLogger(__name__)


DEFAULT_UNIVERSE = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "BRK-B", "JPM", "V"]


def _pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def _build_config(inputs: Dict[str, Any]) -> Config:
    cfg = Config.load("config.yaml")
    cfg.data.provider = inputs["provider"]
    cfg.data.universe = list(inputs["universe"])
    cfg.data.start = inputs["start"].strftime("%Y-%m-%d")
    cfg.data.end = inputs["end"].strftime("%Y-%m-%d")
    cfg.backtest.start = cfg.data.start
    cfg.backtest.end = cfg.data.end
    cfg.backtest.rebalance = f"{inputs['rebalance']}d"
    cfg.system.initial_capital = float(inputs["capital"])

    r = cfg.risk
    r.max_drawdown_pct = inputs["max_drawdown"]
    r.max_position_pct = inputs["max_position"]
    r.max_trade_risk_pct = inputs["max_trade_risk"]
    r.stop_loss_pct = inputs["stop_loss"]
    r.take_profit_pct = inputs["take_profit"]
    r.allow_short = inputs["allow_short"]

    # Agent 启停与权重
    enabled = inputs["agents_enabled"]
    for a in cfg.agents:
        a.enabled = a.id in enabled
        a.allocation = float(inputs[f"alloc_{a.id}"])
    # 重新归一化在 AI 交易员内部完成，这里允许用户原始输入
    return cfg


def sidebar() -> Dict[str, Any]:
    st.sidebar.header("⚙️ 系统配置")

    provider = st.sidebar.selectbox("数据源", ["yahoo", "synthetic"], index=0,
                                    help="yahoo 为真实行情；限流/无网络时自动回退到合成行情")
    universe = st.sidebar.multiselect("股票池", DEFAULT_UNIVERSE, default=DEFAULT_UNIVERSE[:6])
    capital = st.sidebar.number_input("初始资金", min_value=1000.0, value=100000.0, step=1000.0)
    col1, col2 = st.sidebar.columns(2)
    start = col1.date_input("开始日期", value=pd.Timestamp("2023-01-01").date())
    end = col2.date_input("结束日期", value=pd.Timestamp("2024-12-31").date())
    rebalance = st.sidebar.slider("调仓频率（交易日）", 1, 20, 5)

    st.sidebar.subheader("🛡️ 风控参数")
    max_dd = st.sidebar.slider("组合回撤熔断", 0.005, 0.05, 0.01, step=0.005, format="%.3f")
    max_pos = st.sidebar.slider("单票仓位上限", 0.05, 0.5, 0.15, step=0.05)
    max_trade_risk = st.sidebar.slider("单笔风险", 0.005, 0.03, 0.01, step=0.005, format="%.3f")
    stop_loss = st.sidebar.slider("个股止损", 0.02, 0.15, 0.05, step=0.01)
    take_profit = st.sidebar.slider("个股止盈", 0.05, 0.30, 0.10, step=0.01)
    allow_short = st.sidebar.checkbox("允许做空", value=False)

    st.sidebar.subheader("🤖 策略 Agent")
    base_cfg = Config.load("config.yaml")
    agent_ids = [a.id for a in base_cfg.agents]
    agents_enabled = st.sidebar.multiselect("启用 Agent", agent_ids, default=agent_ids)
    allocs = {}
    for a in base_cfg.agents:
        allocs[f"alloc_{a.id}"] = st.sidebar.slider(
            f"{a.id} 权重", 0.0, 1.0, float(a.allocation), step=0.05,
            disabled=(a.id not in agents_enabled), key=f"alloc_{a.id}")

    return {
        "provider": provider, "universe": universe, "capital": capital,
        "start": pd.Timestamp(start), "end": pd.Timestamp(end), "rebalance": rebalance,
        "max_drawdown": max_dd, "max_position": max_pos, "max_trade_risk": max_trade_risk,
        "stop_loss": stop_loss, "take_profit": take_profit, "allow_short": allow_short,
        "agents_enabled": agents_enabled, **allocs,
    }


def render_metrics(result: BacktestResult) -> None:
    m = result.metrics
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("总收益", _pct(m["total_return"]))
    c2.metric("年化收益", _pct(m["annual_return"]))
    c3.metric("夏普比率", f"{m['sharpe']:.2f}")
    c4.metric("最大回撤", _pct(m["max_drawdown"]))
    c5, c6, c7, c8 = st.columns(4)
    c5.metric("年化波动", _pct(m["annual_vol"]))
    c6.metric("胜率", _pct(m["win_rate"]))
    c7.metric("交易笔数", int(m["num_trades"]))
    c8.metric("单笔均盈亏", f"{m['avg_trade_pnl']:.0f}")


def render_equity(result: BacktestResult) -> None:
    st.subheader("📈 权益曲线 vs 基准 (SPY)")
    df = pd.DataFrame({"策略": result.equity})
    if result.benchmark is not None and not result.benchmark.empty:
        df["基准 SPY"] = result.benchmark.reindex(result.equity.index).ffill()
    fig = go.Figure()
    for col in df.columns:
        fig.add_trace(go.Scatter(x=df.index, y=df[col], mode="lines", name=col))
    fig.update_layout(height=420, margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02))
    st.plotly_chart(fig, width="stretch")

    st.subheader("📉 回撤")
    dd = result.drawdown
    fig2 = go.Figure(go.Scatter(x=dd.index, y=dd * 100, mode="lines", name="Drawdown %",
                                fill="tozeroy", line=dict(color="crimson")))
    fig2.update_layout(height=260, margin=dict(l=10, r=10, t=30, b=10),
                       yaxis_title="回撤 (%)")
    st.plotly_chart(fig2, width="stretch")


def render_agents(result: BacktestResult) -> None:
    st.subheader("🤖 多 Agent 盈亏归因")
    ap = result.agent_pnl
    if ap.empty:
        st.info("暂无已平仓交易归因。")
        return
    fig = go.Figure(go.Bar(x=ap["agent_id"], y=ap["total_pnl"],
                           marker_color=ap["total_pnl"].apply(lambda v: "green" if v >= 0 else "red")))
    fig.update_layout(height=320, margin=dict(l=10, r=10, t=30, b=10),
                      yaxis_title="已实现盈亏 (USD)")
    st.plotly_chart(fig, width="stretch")
    st.dataframe(ap, width="stretch", hide_index=True)


def render_tables(result: BacktestResult) -> None:
    tab1, tab2, tab3, tab4 = st.tabs(["当前持仓", "交易记录", "信号日志", "风控事件"])
    with tab1:
        if result.positions.empty:
            st.info("回测结束时无持仓。")
        else:
            st.dataframe(result.positions, width="stretch", hide_index=True)
    with tab2:
        if result.trades.empty:
            st.info("无平仓交易记录。")
        else:
            st.dataframe(result.trades, width="stretch", hide_index=True)
    with tab3:
        if result.signals.empty:
            st.info("无信号记录。")
        else:
            st.dataframe(result.signals.tail(200), width="stretch", hide_index=True)
    with tab4:
        st.write(f"**熔断事件**: {len(result.breaker_log)}  |  **风控拒单**: {len(result.rejection_log)}")
        if result.breaker_log:
            st.dataframe(pd.DataFrame(result.breaker_log), width="stretch", hide_index=True)
        if result.rejection_log:
            st.dataframe(pd.DataFrame(result.rejection_log), width="stretch", hide_index=True)


def render_dashboard() -> None:
    st.set_page_config(page_title="多因子量化美股交易系统", layout="wide")
    st.title("🚀 多因子量化美股交易可视化系统")
    st.caption("多策略 Agent 协同 · AI 交易员统一编排 · 1% 回撤风控 · 一键触发回测")

    inputs = sidebar()

    if "result" not in st.session_state:
        st.session_state.result = None

    if st.sidebar.button("⚡ 一键触发回测", type="primary", width="stretch"):
        if len(inputs["universe"]) < 2:
            st.error("请至少选择 2 只标的。")
        else:
            cfg = _build_config(inputs)
            with st.spinner("AI 交易员正在调度多 Agent 执行回测..."):
                try:
                    result = BacktestEngine(cfg).run()
                    st.session_state.result = result
                except Exception as e:  # noqa: BLE001
                    st.exception(e)
                    st.session_state.result = None

    result: BacktestResult | None = st.session_state.result
    if result is None:
        st.info("👈 在左侧配置参数后点击「一键触发回测」。系统默认使用真实行情（限流时自动回退合成数据）。")
        return

    if "回退" in result.data_source:
        st.warning(f"⚠️ 数据源提示：当前使用 **{result.data_source}**（Yahoo 限流或无网络，已自动回退到确定性合成行情，结果仅供验证系统链路）。")
    else:
        st.success(f"✅ 数据源：{result.data_source} · 标的数 {len(result.config.data.universe)}")

    render_metrics(result)
    render_equity(result)
    render_agents(result)
    render_tables(result)
