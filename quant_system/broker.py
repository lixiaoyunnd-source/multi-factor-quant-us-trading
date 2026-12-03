"""Broker 抽象层：模拟盘实现 + 预留实盘接口。

新增实盘券商（Alpaca / IBKR 等）只需实现 Broker 子类并接入真实下单 API，
AI 交易员与风控逻辑无需改动。
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Dict, Optional

import numpy as np
import pandas as pd

from .config import RiskConfig
from .portfolio import Portfolio
from .types import Fill, Order, Position

log = logging.getLogger(__name__)


class Broker(ABC):
    """券商接口抽象基类。"""

    @abstractmethod
    def submit_order(self, order: Order, price: float, ts: pd.Timestamp) -> Optional[Fill]:
        """提交订单并返回成交回报（若成交）。"""

    @abstractmethod
    def get_portfolio(self) -> Portfolio:
        ...

    @abstractmethod
    def available_cash(self) -> float:
        ...


class SimulatedBroker(Broker):
    """模拟盘 Broker：按参考价加减滑点成交，扣除佣金。"""

    def __init__(self, portfolio: Portfolio, risk_cfg: RiskConfig):
        self.portfolio = portfolio
        self.commission_pct = risk_cfg.commission_pct
        self.slippage_pct = risk_cfg.slippage_pct
        self.allow_short = risk_cfg.allow_short

    def get_portfolio(self) -> Portfolio:
        return self.portfolio

    def available_cash(self) -> float:
        return self.portfolio.cash

    def submit_order(self, order: Order, price: float, ts: pd.Timestamp) -> Optional[Fill]:
        if order.quantity <= 0:
            return None
        if price is None or np.isnan(price) or price <= 0:
            return None

        # 滑点：买在更高价、卖在更低价
        slip = price * self.slippage_pct
        fill_price = price + slip if order.side == "buy" else price - slip

        # 纯多头模式下，卖出不得超过持仓
        if not self.allow_short and order.side == "sell":
            held = self.portfolio.positions.get(order.symbol)
            max_sell = held.quantity if held is not None else 0.0
            if max_sell <= 0:
                return None
            order.quantity = min(order.quantity, max_sell)
            if order.quantity <= 0:
                return None

        notional = abs(order.quantity * fill_price)
        commission = notional * self.commission_pct

        # 买入时检查可用资金（含佣金），不足则缩量
        if order.side == "buy":
            max_affordable = (self.portfolio.cash - commission) / fill_price
            if max_affordable < order.quantity:
                order.quantity = max(0.0, np.floor(max_affordable))
                if order.quantity <= 0:
                    return None

        fill = Fill(
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            price=fill_price,
            commission=commission,
            timestamp=ts,
            order=order,
        )
        self.portfolio.apply_fill(fill, agent_id=order.agent_id)
        return fill
