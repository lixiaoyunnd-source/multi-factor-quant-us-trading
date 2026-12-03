"""系统共享数据类型：信号 / 订单 / 成交 / 持仓 / 风控决策 / 交易记录。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import pandas as pd


@dataclass
class Signal:
    """策略 Agent 产出的交易信号。AI 交易员统一收集后进入风控。"""

    symbol: str
    side: str  # 'buy' | 'sell'
    strength: float  # 0..1，置信度/强度
    agent_id: str
    reason: str = ""
    timestamp: Optional[pd.Timestamp] = None

    def signed_strength(self) -> float:
        return self.strength if self.side == "buy" else -self.strength


@dataclass
class Order:
    """AI 交易员下达给 Broker 的订单。"""

    symbol: str
    side: str  # 'buy' | 'sell'
    quantity: float  # 股数（正数）
    price: float  # 参考/限价
    agent_id: str = "ai_trader"
    reason: str = ""
    order_type: str = "market"
    timestamp: Optional[pd.Timestamp] = None


@dataclass
class Fill:
    """Broker 返回的成交回报。"""

    symbol: str
    side: str
    quantity: float
    price: float
    commission: float
    timestamp: pd.Timestamp
    order: Optional[Order] = None


@dataclass
class Position:
    symbol: str
    quantity: float = 0.0
    avg_entry_price: float = 0.0
    realized_pnl: float = 0.0
    entry_time: Optional[pd.Timestamp] = None
    agent_id: str = ""

    @property
    def is_long(self) -> bool:
        return self.quantity > 0

    @property
    def is_short(self) -> bool:
        return self.quantity < 0


@dataclass
class RiskDecision:
    """风控对订单的审批结果。"""

    approved: bool
    reason: str = ""
    adjusted_quantity: Optional[float] = None


@dataclass
class Trade:
    """一笔完整的平仓交易记录（用于绩效归因）。"""

    symbol: str
    side: str
    quantity: float
    entry_price: float
    exit_price: float
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    pnl: float
    pnl_pct: float = 0.0
    agent_id: str = ""
    reason: str = ""
