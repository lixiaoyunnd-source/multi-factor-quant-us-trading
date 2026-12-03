"""一键触发入口（命令行）：运行回测 → 打印绩效 → 导出结果到 output/。

用法：
  python main.py                         # 按 config.yaml 跑回测
  python main.py --provider synthetic    # 强制合成数据（离线可跑）
  python main.py --start 2022-01-01 --end 2024-12-31 --capital 200000
  python main.py --dashboard             # 启动可视化看板 (等价于 streamlit run app.py)
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
from pathlib import Path

import pandas as pd

from quant_system.backtest import BacktestEngine
from quant_system.config import Config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="多因子量化美股交易系统 - 一键触发")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--provider", choices=["yahoo", "synthetic"], default=None)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--capital", type=float, default=None)
    p.add_argument("--universe", default=None, help="逗号分隔，如 AAPL,MSFT,NVDA")
    p.add_argument("--dashboard", action="store_true", help="启动 Streamlit 可视化看板")
    p.add_argument("--live-check", action="store_true",
                   help="校验券商配置并打印账户快照（只读，不会下单）")
    p.add_argument("--output", default="output", help="结果输出目录")
    return p.parse_args()


def run_backtest(args: argparse.Namespace) -> int:
    cfg = Config.load(args.config)
    if args.provider:
        cfg.data.provider = args.provider
    if args.start:
        cfg.data.start = args.start
        cfg.backtest.start = args.start
    if args.end:
        cfg.data.end = args.end
        cfg.backtest.end = args.end
    if args.capital:
        cfg.system.initial_capital = args.capital
    if args.universe:
        cfg.data.universe = [s.strip() for s in args.universe.split(",") if s.strip()]

    log.info("启动回测 | 数据源=%s | 标的=%d | %s ~ %s | 资金=%.0f",
             cfg.data.provider, len(cfg.data.universe), cfg.data.start, cfg.data.end,
             cfg.system.initial_capital)

    result = BacktestEngine(cfg).run()

    # ---- 打印绩效 ----
    print("\n" + "=" * 56)
    print("  回测绩效  (数据源: %s)" % result.data_source)
    print("=" * 56)
    for k, v in result.metrics.items():
        if k in ("num_trades",):
            print(f"  {k:14s}: {int(v)}")
        elif "rate" in k or "drawdown" in k or "return" in k:
            print(f"  {k:14s}: {v*100:>9.2f}%")
        else:
            print(f"  {k:14s}: {v:>10.4f}")
    print("-" * 56)
    print(f"  权益曲线点数 : {len(result.equity)}")
    print(f"  交易笔数     : {len(result.trades)}")
    print(f"  熔断事件     : {len(result.breaker_log)}    风控拒单: {len(result.rejection_log)}")
    if not result.agent_pnl.empty:
        print("  Agent 盈亏归因:")
        for _, row in result.agent_pnl.iterrows():
            print(f"    - {row['agent_id']:14s} PnL={row['total_pnl']:>10.0f}  "
                  f"笔数={int(row['num_trades'])}  胜率={row['win_rate']*100:.0f}%")
    print("=" * 56)

    # ---- 导出结果 ----
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    result.equity.to_csv(out / "equity_curve.csv", header=["equity"])
    result.drawdown.to_csv(out / "drawdown.csv", header=["drawdown"])
    if not result.trades.empty:
        result.trades.to_csv(out / "trades.csv", index=False)
    if not result.agent_pnl.empty:
        result.agent_pnl.to_csv(out / "agent_pnl.csv", index=False)
    summary = {
        "data_source": result.data_source,
        "universe": cfg.data.universe,
        "period": [cfg.data.start, cfg.data.end],
        "initial_capital": cfg.system.initial_capital,
        "metrics": result.metrics,
        "num_trades": int(result.metrics.get("num_trades", 0)),
        "breaker_events": len(result.breaker_log),
        "risk_rejections": len(result.rejection_log),
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str),
                                      encoding="utf-8")
    log.info("结果已导出到: %s", out.resolve())
    return 0


def run_live_check(args: argparse.Namespace) -> int:
    """只读校验券商配置：打印模式与账户快照，绝不下单。"""
    from quant_system.live_broker import make_broker

    cfg = Config.load(args.config)
    print(f"券商模式: {cfg.broker.mode}  |  paper: {cfg.broker.paper}  |  "
          f"allow_live_trading: {cfg.broker.allow_live_trading}")
    try:
        broker = make_broker(cfg, None)
    except RuntimeError as e:
        print(f"[配置错误] {e}")
        return 2

    try:
        pf = broker.get_portfolio()
        cash = broker.available_cash()
    except NotImplementedError as e:
        print(f"[未接通] {e}")
        return 3
    except Exception as e:  # noqa: BLE001
        print(f"[连接失败] {type(e).__name__}: {e}")
        return 4

    print("-" * 56)
    print(f"账户权益 : {pf.initial_capital:,.2f}")
    print(f"可用现金 : {cash:,.2f}")
    print(f"持仓数量 : {len(pf.positions)}")
    for sym, pos in pf.positions.items():
        print(f"  - {sym:6s} qty={pos.quantity:>10.2f}  avg={pos.avg_entry_price:>10.4f}")
    print("-" * 56)
    print("自检完成：未发起任何交易委托。")
    return 0


def main() -> int:
    args = parse_args()
    if args.live_check:
        return run_live_check(args)
    if args.dashboard:
        cmd = [sys.executable, "-m", "streamlit", "run", "app.py", "--server.headless", "true"]
        log.info("启动可视化看板: %s", " ".join(cmd))
        return subprocess.call(cmd)
    return run_backtest(args)


if __name__ == "__main__":
    raise SystemExit(main())
