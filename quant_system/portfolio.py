"""组合状态管理：持仓、现金、权益曲线、已实现盈亏、交易记录。

负责正确的复式记账（支持多空），并维护权益峰值供风控熔断使用。
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .types import Fill, Position, Trade

log = logging.getLogger(__name__)


class Portfolio:
    def __init__(self, initial_capital: float):
        self.initial_capital = float(initial_capital)
        self.cash = float(initial_capital)
        self.positions: Dict[str, Position] = {}
        self.realized_pnl = 0.0
        self.equity_curve: List[Tuple[pd.Timestamp, float]] = []
        self.peak_equity = float(initial_capital)
        self.trades: List[Trade] = []
        self._last_equity = float(initial_capital)

    # ---- 市值与权益 ----
    def market_value(self, prices: pd.Series) -> float:
        mv = 0.0
        for sym, pos in self.positions.items():
            p = prices.get(sym)
            if p is not None and not np.isnan(p):
                mv += pos.quantity * p
        return mv

    def equity(self, prices: pd.Series) -> float:
        return self.cash + self.market_value(prices)

    def update_market(self, prices: pd.Series, ts: pd.Timestamp) -> float:
        eq = self.equity(prices)
        self._last_equity = eq
        self.peak_equity = max(self.peak_equity, eq)
        self.equity_curve.append((ts, eq))
        return eq

    def current_weights(self, prices: pd.Series) -> Dict[str, float]:
        eq = self.equity(prices)
        if eq <= 0:
            return {}
        return {
            sym: (pos.quantity * prices.get(sym, 0.0)) / eq
            for sym, pos in self.positions.items()
        }

    # ---- 成交记账 ----
    def apply_fill(self, fill: Fill, agent_id: str = "") -> None:
        sym = fill.symbol
        signed = fill.quantity if fill.side == "buy" else -fill.quantity
        price = fill.price
        # 现金变动（买入付出现金，卖出收入现金），并扣除佣金
        self.cash -= signed * price
        self.cash -= fill.commission

        pos = self.positions.get(sym)
        if pos is None or pos.quantity == 0:
            pos = Position(
                symbol=sym,
                quantity=signed,
                avg_entry_price=price,
                entry_time=fill.timestamp,
                agent_id=agent_id,
            )
            self.positions[sym] = pos
            return

        old_qty = pos.quantity
        new_qty = old_qty + signed

        if old_qty * signed >= 0:
            # 同向加仓：更新加权平均成本
            if abs(new_qty) > abs(old_qty) and new_qty != 0:
                pos.avg_entry_price = (
                    pos.avg_entry_price * old_qty + price * signed
                ) / new_qty
            pos.quantity = new_qty
        else:
            # 反向：先平掉旧仓，再视情况开反向仓
            closed = min(abs(signed), abs(old_qty))
            direction = 1.0 if old_qty > 0 else -1.0
            pnl = (price - pos.avg_entry_price) * closed * direction
            pos.realized_pnl += pnl
            self.realized_pnl += pnl

            # 记录完整平仓交易
            entry_t = pos.entry_time or fill.timestamp
            trade = Trade(
                symbol=sym,
                side="long" if direction > 0 else "short",
                quantity=closed,
                entry_price=pos.avg_entry_price,
                exit_price=price,
                entry_time=entry_t,
                exit_time=fill.timestamp,
                pnl=pnl,
                pnl_pct=pnl / (abs(pos.avg_entry_price) * closed) if pos.avg_entry_price else 0.0,
                agent_id=pos.agent_id or agent_id,
                reason=fill.order.reason if fill.order else "",
            )
            self.trades.append(trade)

            remaining = signed - direction * closed  # 平仓后剩余的反向量
            pos.quantity = new_qty
            if new_qty == 0:
                pos.avg_entry_price = 0.0
                pos.entry_time = None
                pos.agent_id = ""
            else:
                # 已反向开仓
                pos.avg_entry_price = price
                pos.entry_time = fill.timestamp
                pos.agent_id = agent_id

        if pos.quantity == 0:
            self.positions.pop(sym, None)

    # ---- 绩效 ----
    def equity_series(self) -> pd.Series:
        if not self.equity_curve:
            return pd.Series(dtype=float)
        idx = [t for t, _ in self.equity_curve]
        vals = [v for _, v in self.equity_curve]
        return pd.Series(vals, index=idx).sort_index()

    def drawdown_series(self) -> pd.Series:
        eq = self.equity_series()
        if eq.empty:
            return eq
        running_peak = eq.cummax()
        return (eq - running_peak) / running_peak

    def total_return(self) -> float:
        eq = self.equity_series()
        if eq.empty:
            return 0.0
        return eq.iloc[-1] / self.initial_capital - 1.0
