"""风控回归测试：熔断恢复与止损冷却。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quant_system.config import RiskConfig  # noqa: E402
from quant_system.portfolio import Portfolio  # noqa: E402
from quant_system.risk_manager import RiskManager  # noqa: E402
from quant_system.types import Fill, Order  # noqa: E402


class RiskControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dates = pd.bdate_range("2024-01-01", periods=20)

    def test_breaker_recovers_with_staged_exposure(self) -> None:
        cfg = RiskConfig()
        cfg.max_drawdown_pct = 0.01
        cfg.breaker_cooldown_days = 2
        cfg.recovery_stage_days = 2
        risk = RiskManager(cfg)

        risk.update_drawdown(100000.0, self.dates[0])
        active, _ = risk.update_drawdown(98000.0, self.dates[1])
        self.assertTrue(active, "回撤超过阈值后应触发熔断")

        for i in (2, 3):
            active, _ = risk.update_drawdown(98000.0, self.dates[i])
            self.assertTrue(active, f"冷却期内第 {i} 日不应解除熔断")

        active, _ = risk.update_drawdown(98000.0, self.dates[4])
        self.assertFalse(active, "冷却结束后应允许恢复交易")
        self.assertAlmostEqual(risk.current_exposure_cap, 0.25)

        risk.update_drawdown(98000.0, self.dates[5])
        self.assertAlmostEqual(risk.current_exposure_cap, 0.25)
        risk.update_drawdown(98000.0, self.dates[6])
        self.assertAlmostEqual(risk.current_exposure_cap, 0.50)
        risk.update_drawdown(98000.0, self.dates[7])
        self.assertAlmostEqual(risk.current_exposure_cap, 0.50)
        risk.update_drawdown(98000.0, self.dates[8])
        self.assertAlmostEqual(risk.current_exposure_cap, 1.00)
        self.assertFalse(risk.breaker_active, "权益保持不变时不应在恢复后反复熔断")

    def test_stop_loss_cooldown_blocks_only_stopped_symbol(self) -> None:
        cfg = RiskConfig()
        cfg.stop_cooldown_days = 2
        risk = RiskManager(cfg)
        portfolio = Portfolio(100000.0)
        prices = pd.Series({"AAPL": 100.0, "MSFT": 100.0})
        risk.update_drawdown(100000.0, self.dates[0])

        stop_order = Order(symbol="AAPL", side="sell", quantity=1.0, price=95.0,
                           reason="止损 -5.00%", timestamp=self.dates[1])
        stop_fill = Fill(symbol="AAPL", side="sell", quantity=1.0, price=95.0,
                         commission=0.0, timestamp=self.dates[1], order=stop_order)
        risk.on_fill(stop_fill)
        risk.update_drawdown(100000.0, self.dates[1])

        for i in (2, 3):
            buy = Order(symbol="AAPL", side="buy", quantity=10.0, price=100.0,
                        timestamp=self.dates[i])
            decision = risk.evaluate_order(buy, portfolio, prices, self.dates[i])
            self.assertFalse(decision.approved, f"止损冷却期第 {i} 日不应允许回购")
            self.assertIn("止损冷却", decision.reason)

            other = Order(symbol="MSFT", side="buy", quantity=10.0, price=100.0,
                          timestamp=self.dates[i])
            self.assertTrue(risk.evaluate_order(other, portfolio, prices, self.dates[i]).approved,
                            "冷却只应限制止损标的，不应影响其他标的")
            risk.update_drawdown(100000.0, self.dates[i])

        buy = Order(symbol="AAPL", side="buy", quantity=10.0, price=100.0,
                    timestamp=self.dates[4])
        decision = risk.evaluate_order(buy, portfolio, prices, self.dates[4])
        self.assertTrue(decision.approved, "冷却结束后应允许重新买入")


if __name__ == "__main__":
    unittest.main()
