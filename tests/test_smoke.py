"""冒烟测试：用合成行情跑通「数据 → 因子 → Agent → 风控 → AI交易员 → Broker → 回测」全链路。

运行：python -m tests.test_smoke  或  python tests/test_smoke.py
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# 允许直接运行脚本时也能导入 quant_system
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quant_system.backtest import BacktestEngine  # noqa: E402
from quant_system.config import Config  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main() -> int:
    cfg = Config.load("config.yaml")
    # 离线稳定测试：强制合成数据 + 小区间
    cfg.data.provider = "synthetic"
    cfg.data.universe = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "JPM"]
    cfg.data.start = "2023-01-01"
    cfg.data.end = "2024-06-30"
    cfg.backtest.start = cfg.data.start
    cfg.backtest.end = cfg.data.end
    cfg.system.initial_capital = 100000.0

    engine = BacktestEngine(cfg)
    result = engine.run()

    print("\n===== 回测绩效 =====")
    for k, v in result.metrics.items():
        if isinstance(v, float) and k not in ("num_trades",):
            print(f"  {k:14s}: {v:>10.4f}  ({v*100:>8.2f}%)" if "rate" in k or "drawdown" in k or "return" in k or "pnl" in k else f"  {k:14s}: {v:>10.4f}")
        else:
            print(f"  {k:14s}: {v:>10}")

    print(f"\n权益曲线点数: {len(result.equity)}  交易笔数: {len(result.trades)}")
    print(f"Agent 归因:\n{result.agent_pnl.to_string(index=False)}")
    print(f"熔断事件: {len(result.breaker_log)}  风控拒单: {len(result.rejection_log)}")

    # 基本断言
    assert result.equity is not None and len(result.equity) > 10, "权益曲线过短"
    assert result.equity.isna().sum() == 0, "权益曲线含 NaN"
    assert len(result.signals) > 0, "没有产生任何信号"
    print("\n✅ 冒烟测试通过：全链路运行正常。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
