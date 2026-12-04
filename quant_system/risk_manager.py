"""风控模块：1% 组合回撤熔断 + 单笔 1% 风险仓位 + 单票/总敞口上限 + 止损止盈。

所有订单在送达 Broker 前必须经过 RiskManager.evaluate_order 审批；
AI 交易员每步先更新回撤状态、再生成止损止盈退出单、最后审批新信号订单。
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .config import RiskConfig
from .portfolio import Portfolio
from .types import Fill, Order, RiskDecision

log = logging.getLogger(__name__)


class RiskManager:
    def __init__(self, cfg: RiskConfig):
        self.cfg = cfg
        self.peak_equity: float = 0.0
        self.breaker_active: bool = False
        self.breaker_log: List[dict] = []
        self.rejection_log: List[dict] = []
        self._calendar: Dict[pd.Timestamp, int] = {}
        self._breaker_day: Optional[int] = None
        self._recovery_stage: int = 0  # 0=正常，1=25%，2=50%
        self._stage_day: Optional[int] = None
        self.stop_cooldowns: Dict[str, int] = {}

    @property
    def current_exposure_cap(self) -> float:
        """当前允许的总多头敞口；恢复期为正常上限的 25% / 50%。"""
        if self.breaker_active:
            return 0.0
        if self._recovery_stage == 1:
            return self.cfg.max_total_exposure * 0.25
        if self._recovery_stage == 2:
            return self.cfg.max_total_exposure * 0.50
        return self.cfg.max_total_exposure

    def _day_number(self, ts: Optional[pd.Timestamp]) -> int:
        """返回交易日序号；收盘前的新日期取下一序号。"""
        if ts is None:
            return max(0, len(self._calendar) - 1)
        ts = pd.Timestamp(ts)
        return self._calendar.get(ts, len(self._calendar))

    def on_fill(self, fill: Fill) -> None:
        """止损成交后开始计算该标的的冷却期。"""
        order = fill.order
        if fill.side == "sell" and order and order.reason.startswith("止损"):
            self.stop_cooldowns[fill.symbol] = self._day_number(fill.timestamp)

    # ---- 回撤熔断 ----
    def update_drawdown(self, equity: float, ts: pd.Timestamp) -> tuple[bool, float]:
        ts = pd.Timestamp(ts)
        if ts not in self._calendar:
            self._calendar[ts] = len(self._calendar)
        day = self._calendar[ts]

        self.peak_equity = max(self.peak_equity, equity)
        drawdown = 0.0
        if self.peak_equity > 0:
            drawdown = (self.peak_equity - equity) / self.peak_equity

        if drawdown > self.cfg.max_drawdown_pct and not self.breaker_active:
            self.breaker_active = True
            self._breaker_day = day
            self._recovery_stage = 0
            self._stage_day = None
            self.breaker_log.append(
                {"ts": ts, "event": "TRIPPED", "equity": equity, "peak": self.peak_equity, "drawdown": drawdown}
            )
            log.warning("⚠ 回撤熔断触发: drawdown=%.2f%% (峰值 %.0f / 当前 %.0f)，停止新开仓并降仓",
                        drawdown * 100, self.peak_equity, equity)
        elif self.breaker_active and equity >= self.peak_equity * 0.9999:
            # 冷却期内收复新高 -> 直接恢复正常交易
            self.breaker_active = False
            self._recovery_stage = 0
            self.breaker_log.append(
                {"ts": ts, "event": "RESET", "equity": equity, "peak": self.peak_equity, "drawdown": drawdown}
            )
            log.info("✓ 权益创新高 %.0f，回撤熔断解除", equity)
        elif self.breaker_active and day - self._breaker_day > self.cfg.breaker_cooldown_days:
            # 冷却结束 -> 从 25% 敞口开始恢复，并重置本轮风控高水位
            self.breaker_active = False
            self._recovery_stage = 1
            self._stage_day = day
            self.peak_equity = equity
            drawdown = 0.0
            self.breaker_log.append(
                {"ts": ts, "event": "RECOVERY", "stage": 1, "exposure_cap": self.current_exposure_cap,
                 "equity": equity, "drawdown": drawdown}
            )
            log.info("✓ 熔断冷却结束，以 25% 敞口恢复交易")
        elif self._recovery_stage and day - self._stage_day >= self.cfg.recovery_stage_days:
            if self._recovery_stage == 1:
                self._recovery_stage = 2
                exposure = 50
            else:
                self._recovery_stage = 0
                exposure = 100
            self._stage_day = day
            self.breaker_log.append(
                {"ts": ts, "event": "RECOVERY", "stage": self._recovery_stage,
                 "exposure_cap": self.current_exposure_cap, "equity": equity, "drawdown": drawdown}
            )
            log.info("✓ 恢复期敞口提升至 %d%%", exposure)
        return self.breaker_active, drawdown

    # ---- 订单审批 ----
    def evaluate_order(self, order: Order, portfolio: Portfolio, prices: pd.Series,
                       ts: Optional[pd.Timestamp] = None) -> RiskDecision:
        cfg = self.cfg
        price = prices.get(order.symbol)
        if price is None or np.isnan(price):
            return RiskDecision(False, f"{order.symbol} 无有效价格")

        equity = portfolio.equity(prices)
        if equity <= 0:
            return RiskDecision(False, "权益 <= 0，停止交易")

        # 1) 熔断期间禁止买入（允许卖出降仓）
        if self.breaker_active and order.side == "buy":
            self._reject(order, "回撤熔断中，禁止新开仓")
            return RiskDecision(False, "回撤熔断中，禁止新开仓")

        pos = portfolio.positions.get(order.symbol)
        cur_qty = pos.quantity if pos else 0.0

        if order.side == "buy":
            # 2) 止损后按交易日冷却，仅限制该标的的重新买入
            stop_day = self.stop_cooldowns.get(order.symbol)
            if stop_day is not None and cfg.stop_cooldown_days > 0:
                current_day = self._day_number(ts if ts is not None else order.timestamp)
                elapsed = current_day - stop_day
                if elapsed <= cfg.stop_cooldown_days:
                    remaining = cfg.stop_cooldown_days - elapsed + 1
                    reason = f"{order.symbol} 止损冷却中，还需 {remaining} 个交易日"
                    self._reject(order, reason)
                    return RiskDecision(False, reason)

            # 3) 最大持仓数限制
            open_count = sum(1 for p in portfolio.positions.values() if p.quantity != 0)
            if cur_qty <= 0 and open_count >= cfg.max_open_positions:
                self._reject(order, f"持仓数已达上限 {cfg.max_open_positions}")
                return RiskDecision(False, f"持仓数已达上限 {cfg.max_open_positions}")

            new_qty = cur_qty + order.quantity
            new_weight = (new_qty * price) / equity

            # 3) 单票仓位上限
            if new_weight > cfg.max_position_pct:
                allowed_qty = (cfg.max_position_pct * equity) / price - cur_qty
                order.quantity = max(0.0, np.floor(allowed_qty))
                if order.quantity <= 0:
                    self._reject(order, f"单票仓位将超过上限 {cfg.max_position_pct:.0%}")
                    return RiskDecision(False, f"单票仓位将超过上限 {cfg.max_position_pct:.0%}")

            # 4) 单笔风险 sizing：risk_amount / stop_distance
            stop_distance = price * cfg.stop_loss_pct
            if stop_distance > 0:
                risk_amount = equity * cfg.max_trade_risk_pct
                max_qty_by_risk = risk_amount / stop_distance
                if order.quantity > max_qty_by_risk:
                    order.quantity = max(0.0, np.floor(max_qty_by_risk))
                    if order.quantity <= 0:
                        self._reject(order, "单笔风险 sizing 后数量为 0")
                        return RiskDecision(False, "单笔风险 sizing 后数量为 0")

            if order.quantity <= 0:
                return RiskDecision(False, "调整后数量 <= 0")
            return RiskDecision(True, "approved", adjusted_quantity=order.quantity)

        else:  # sell
            if not cfg.allow_short and cur_qty <= 0:
                return RiskDecision(False, "纯多头模式，无持仓可卖")
            # 卖出不得超过持仓（纯多头）；允许做空时可超额
            if not cfg.allow_short:
                order.quantity = min(order.quantity, cur_qty)
            if order.quantity <= 0:
                return RiskDecision(False, "卖出数量 <= 0")
            return RiskDecision(True, "approved", adjusted_quantity=order.quantity)

    # ---- 止损 / 止盈退出单 ----
    def generate_risk_exit_orders(self, portfolio: Portfolio, prices: pd.Series, ts: pd.Timestamp) -> List[Order]:
        cfg = self.cfg
        orders: List[Order] = []
        for sym, pos in list(portfolio.positions.items()):
            price = prices.get(sym)
            if price is None or np.isnan(price) or pos.avg_entry_price <= 0 or pos.quantity == 0:
                continue
            if pos.quantity > 0:
                ret = price / pos.avg_entry_price - 1.0
                if ret <= -cfg.stop_loss_pct:
                    orders.append(self._close_order(sym, pos.quantity, price, ts, f"止损 {ret:.2%}"))
                elif ret >= cfg.take_profit_pct:
                    orders.append(self._close_order(sym, pos.quantity, price, ts, f"止盈 {ret:.2%}"))
            elif pos.quantity < 0 and cfg.allow_short:
                ret = pos.avg_entry_price / price - 1.0
                if ret <= -cfg.stop_loss_pct or ret >= cfg.take_profit_pct:
                    orders.append(self._close_order(sym, abs(pos.quantity), price, ts, "空头止损/止盈"))
        return orders

    # ---- 熔断清仓单 ----
    def generate_breaker_orders(self, portfolio: Portfolio, prices: pd.Series, ts: pd.Timestamp) -> List[Order]:
        """熔断触发时，生成清仓单把所有持仓降到 0。"""
        orders: List[Order] = []
        for sym, pos in list(portfolio.positions.items()):
            price = prices.get(sym)
            if price is None or np.isnan(price):
                continue
            if pos.quantity > 0:
                orders.append(self._close_order(sym, pos.quantity, price, ts, "熔断清仓"))
            elif pos.quantity < 0:
                orders.append(Order(symbol=sym, side="buy", quantity=abs(pos.quantity), price=price,
                                    agent_id="risk", reason="熔断平仓", timestamp=ts))
        return orders

    @staticmethod
    def _close_order(sym: str, qty: float, price: float, ts: pd.Timestamp, reason: str) -> Order:
        return Order(symbol=sym, side="sell", quantity=qty, price=price, agent_id="risk", reason=reason, timestamp=ts)

    def _reject(self, order: Order, reason: str) -> None:
        self.rejection_log.append({"symbol": order.symbol, "side": order.side, "reason": reason})
