"""回测引擎：事件驱动的日频回测 + 绩效统计 + Agent 盈亏归因。

时序约定（避免未来函数）：
  - 每个交易日收盘后生成信号/订单（使用截至当日的因子与收盘价）
  - 订单在下一交易日开盘成交（加滑点与佣金）
  - 止损/止盈/回撤熔断每日检查，触发后下一开盘执行
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .ai_trader import AITrader
from .broker import SimulatedBroker
from .config import Config
from .data_provider import make_provider
from .event_bus import EventBus
from .portfolio import Portfolio
from .risk_manager import RiskManager

log = logging.getLogger(__name__)


@dataclass
class BacktestResult:
    equity: pd.Series
    drawdown: pd.Series
    benchmark: pd.Series
    metrics: Dict[str, float]
    trades: pd.DataFrame
    positions: pd.DataFrame
    agent_pnl: pd.DataFrame
    signals: pd.DataFrame
    breaker_log: List[dict]
    rejection_log: List[dict]
    config: Config
    data_source: str = ""
    bus_history: List[dict] = field(default_factory=list)


def _parse_rebalance(rebalance: str) -> int:
    """把 '5d' 解析为交易日间隔数。"""
    s = str(rebalance).strip().lower()
    digits = "".join(ch for ch in s if ch.isdigit())
    n = int(digits) if digits else 5
    return max(1, n)


def _align_panel(panel: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
    """把多只标的的 OHLCV 对齐到共同交易日索引，前向填充。"""
    if not panel:
        return {}
    common = None
    for df in panel.values():
        idx = df.index
        common = idx if common is None else common.intersection(idx)
    common = common.sort_values()
    aligned = {}
    for sym, df in panel.items():
        a = df.reindex(common).ffill().dropna(how="all")
        aligned[sym] = a
    return aligned


def _extract_field(aligned: Dict[str, pd.DataFrame], field: str) -> pd.DataFrame:
    return pd.DataFrame({s: df[field] for s, df in aligned.items()}).sort_index()


def compute_metrics(equity: pd.Series, trades: pd.DataFrame, initial_capital: float) -> Dict[str, float]:
    if equity.empty or len(equity) < 2:
        return {"total_return": 0.0, "annual_return": 0.0, "annual_vol": 0.0,
                "sharpe": 0.0, "sortino": 0.0, "max_drawdown": 0.0,
                "win_rate": 0.0, "num_trades": 0, "avg_trade_pnl": 0.0}
    rets = equity.pct_change().dropna()
    n = len(equity)
    total = equity.iloc[-1] / initial_capital - 1.0
    ann_ret = (1 + total) ** (252.0 / n) - 1.0 if n > 0 else 0.0
    ann_vol = rets.std() * math.sqrt(252) if len(rets) > 1 else 0.0
    sharpe = ann_ret / ann_vol if ann_vol > 0 else 0.0
    downside = rets[rets < 0]
    sortino = ann_ret / (downside.std() * math.sqrt(252)) if len(downside) > 1 and downside.std() > 0 else 0.0
    running_peak = equity.cummax()
    max_dd = ((equity - running_peak) / running_peak).min()

    win_rate = 0.0
    avg_pnl = 0.0
    num = 0
    if trades is not None and not trades.empty:
        num = len(trades)
        wins = (trades["pnl"] > 0).sum()
        win_rate = wins / num if num else 0.0
        avg_pnl = trades["pnl"].mean()
    return {
        "total_return": total,
        "annual_return": ann_ret,
        "annual_vol": ann_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "max_drawdown": float(max_dd) if not pd.isna(max_dd) else 0.0,
        "win_rate": win_rate,
        "num_trades": num,
        "avg_trade_pnl": float(avg_pnl) if not pd.isna(avg_pnl) else 0.0,
    }


class BacktestEngine:
    def __init__(self, config: Config):
        self.cfg = config

    def run(self, progress_cb=None) -> BacktestResult:
        cfg = self.cfg
        provider = make_provider(cfg.data.provider)

        # 加载并对齐行情
        panel = provider.get_panel(cfg.data.universe, cfg.data.start, cfg.data.end)
        if len(panel) < 2:
            raise RuntimeError("可用标的不足，无法回测（检查网络或使用 synthetic 数据源）")
        aligned = _align_panel(panel)
        closes = _extract_field(aligned, "close")
        opens = _extract_field(aligned, "open")
        volumes = _extract_field(aligned, "volume")

        # 基准
        bench_eq = self._load_benchmark(provider, closes.index)

        # 组件装配
        portfolio = Portfolio(cfg.system.initial_capital)
        risk = RiskManager(cfg.risk)
        broker = SimulatedBroker(portfolio, cfg.risk)
        bus = EventBus()
        trader = AITrader(cfg, broker, risk, bus)
        trader.build_agents()
        trader.prepare_panels(closes, volumes)

        rebalance_n = _parse_rebalance(cfg.backtest.rebalance)
        dates = closes.index
        n = len(dates)
        warmup = max(cfg.factors.momentum_lookback, cfg.factors.volatility_lookback, cfg.factors.reversal_lookback) + 5
        warmup = min(warmup, n - 2)

        pending: List = []
        for i in range(warmup, n):
            ts = dates[i]
            open_prices = opens.iloc[i]
            close_prices = closes.iloc[i]

            # 1) 上一日生成的订单在今日开盘成交
            if pending:
                trader.approve_and_execute(pending, open_prices, ts)
                pending = []

            # 2) 按收盘价估值并更新风控熔断状态
            equity = portfolio.update_market(close_prices, ts)
            risk.update_drawdown(equity, ts)

            # 3) 生成下一交易日开盘待执行的订单（风控退出 + 调仓信号）
            if i < n - 1:
                next_ts = dates[i + 1]
                risk_orders = trader.get_risk_orders(close_prices, ts)
                rebalance = ((i - warmup) % rebalance_n == 0)
                sig_orders = []
                if rebalance and not risk.breaker_active:
                    signals = trader.collect_signals(i)
                    targets, dominant = trader.build_target_weights(signals, close_prices)
                    sig_orders = trader.build_orders(targets, close_prices, next_ts, dominant)
                pending = risk_orders + sig_orders

            if progress_cb:
                progress_cb(i - warmup + 1, n - warmup)

        # 收尾：把最后一日的权益计入
        if dates[-1] != portfolio.equity_curve[-1][0]:
            portfolio.update_market(closes.iloc[-1], dates[-1])

        return self._build_result(portfolio, risk, trader, bench_eq, bus, provider.source_name)

    def _load_benchmark(self, provider, idx) -> pd.Series:
        try:
            bench = provider.get_bars(self.cfg.data.benchmark, self.cfg.data.start, self.cfg.data.end)
            bench_close = bench["close"].reindex(idx).ffill()
            first_valid = bench_close.first_valid_index()
            if first_valid is None:
                return pd.Series(dtype=float)
            base = bench_close.loc[first_valid]
            return (bench_close / base) * self.cfg.system.initial_capital
        except Exception as e:  # noqa: BLE001
            log.warning("基准加载失败: %s", e)
            return pd.Series(dtype=float)

    def _build_result(self, portfolio: Portfolio, risk: RiskManager, trader: AITrader,
                      bench_eq: pd.Series, bus: EventBus, data_source: str = "") -> BacktestResult:
        eq = portfolio.equity_series()
        dd = portfolio.drawdown_series()
        trades_df = self._trades_to_df(portfolio.trades)
        positions_df = self._positions_to_df(portfolio)
        agent_pnl = self._agent_attribution(trades_df)
        signals_df = self._signals_to_df(trader.signals_log)
        metrics = compute_metrics(eq, trades_df, portfolio.initial_capital)
        return BacktestResult(
            equity=eq, drawdown=dd, benchmark=bench_eq, metrics=metrics,
            trades=trades_df, positions=positions_df, agent_pnl=agent_pnl,
            signals=signals_df, breaker_log=risk.breaker_log,
            rejection_log=risk.rejection_log, config=self.cfg, data_source=data_source,
            bus_history=bus.history,
        )

    @staticmethod
    def _trades_to_df(trades) -> pd.DataFrame:
        if not trades:
            return pd.DataFrame(columns=["symbol", "side", "quantity", "entry_price", "exit_price",
                                         "entry_time", "exit_time", "pnl", "pnl_pct", "agent_id", "reason"])
        rows = []
        for t in trades:
            rows.append({
                "symbol": t.symbol, "side": t.side, "quantity": t.quantity,
                "entry_price": t.entry_price, "exit_price": t.exit_price,
                "entry_time": t.entry_time, "exit_time": t.exit_time,
                "pnl": t.pnl, "pnl_pct": t.pnl_pct, "agent_id": t.agent_id, "reason": t.reason,
            })
        return pd.DataFrame(rows)

    @staticmethod
    def _positions_to_df(portfolio: Portfolio) -> pd.DataFrame:
        rows = []
        for sym, pos in portfolio.positions.items():
            rows.append({"symbol": sym, "quantity": pos.quantity,
                         "avg_entry": pos.avg_entry_price, "realized_pnl": pos.realized_pnl,
                         "agent_id": pos.agent_id})
        return pd.DataFrame(rows)

    @staticmethod
    def _agent_attribution(trades_df: pd.DataFrame) -> pd.DataFrame:
        if trades_df.empty:
            return pd.DataFrame(columns=["agent_id", "total_pnl", "num_trades", "win_rate"])
        g = trades_df.groupby("agent_id").agg(
            total_pnl=("pnl", "sum"), num_trades=("pnl", "count"),
            win_rate=("pnl", lambda x: (x > 0).mean()),
        ).reset_index()
        return g.sort_values("total_pnl", ascending=False)

    @staticmethod
    def _signals_to_df(signals) -> pd.DataFrame:
        if not signals:
            return pd.DataFrame(columns=["timestamp", "agent_id", "symbol", "side", "strength", "reason"])
        rows = [{"timestamp": s.timestamp, "agent_id": s.agent_id, "symbol": s.symbol,
                 "side": s.side, "strength": s.strength, "reason": s.reason} for s in signals]
        return pd.DataFrame(rows)
