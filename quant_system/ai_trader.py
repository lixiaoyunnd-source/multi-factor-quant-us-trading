"""AI 交易员（统一编排器）：多个策略 Agent 协同完成整个交易过程。

职责（单一步骤 run_step 内完成）：
  1. 收集所有启用 Agent 的信号（事件总线广播，便于可视化/归因）
  2. 按各 Agent 的 allocation 加权聚合，得到每只标的的目标权重
  3. 结合当前持仓计算所需调仓订单
  4. 全部订单经风控审批（仓位/单笔风险/熔断/纯多头保护）
  5. 审批通过的订单下达 Broker 执行，并广播成交回报
  6. 止损 / 止盈 / 回撤熔断的风险退出单由风控模块生成并同样走审批执行

AI 交易员是整个系统的唯一入口：一键触发即调用 BacktestEngine 驱动 run_step。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .agents import StrategyAgent, build_agent
from .broker import Broker
from .config import AgentConfig, Config
from .event_bus import (TOPIC_BREAKER, TOPIC_FILL, TOPIC_LOG, TOPIC_ORDER,
                        TOPIC_RISK_ALERT, TOPIC_SIGNAL, EventBus)
from .factors import MultiFactorComposite
from .portfolio import Portfolio
from .risk_manager import RiskManager
from .types import Order, Signal

log = logging.getLogger(__name__)


class AITrader:
    def __init__(self, config: Config, broker: Broker, risk: RiskManager, bus: Optional[EventBus] = None):
        self.cfg = config
        self.broker = broker
        self.risk = risk
        self.bus = bus or EventBus()
        self.portfolio: Portfolio = broker.get_portfolio()
        self.agents: List[StrategyAgent] = []
        self.alloc_map: Dict[str, float] = {}
        self.panels: Dict[str, pd.DataFrame] = {}
        self.signals_log: List[Signal] = []
        self.step_counter = 0

    # ---- 初始化 ----
    def build_agents(self) -> None:
        self.agents = [build_agent(a) for a in self.cfg.enabled_agents()]
        total = sum(a.allocation for a in self.agents) or 1.0
        self.alloc_map = {a.id: a.allocation / total for a in self.agents}
        log.info("AI 交易员已加载 %d 个策略 Agent: %s", len(self.agents),
                 [(a.id, round(self.alloc_map[a.id], 2)) for a in self.agents])

    def prepare_panels(self, closes: pd.DataFrame, volumes: Optional[pd.DataFrame] = None) -> None:
        """预计算因子面板（整段回测只算一次，提升性能）。"""
        fc = self.cfg.factors
        from .factors import MomentumFactor, ReversalFactor, VolatilityFactor

        momentum = MomentumFactor(fc.momentum_lookback).compute(closes)
        volatility = VolatilityFactor(fc.volatility_lookback).compute(closes)
        reversal = ReversalFactor(fc.reversal_lookback).compute(closes)
        returns = closes.pct_change()

        # 多因子合成（各 Agent 配置的因子）
        factor_names = ["momentum", "volatility", "reversal"]
        composite = MultiFactorComposite(factor_names, lookbacks={
            "momentum": fc.momentum_lookback,
            "volatility": fc.volatility_lookback,
            "reversal": fc.reversal_lookback,
        }).compute(closes, volumes)

        self.panels = {
            "closes": closes,
            "returns": returns,
            "momentum": momentum,
            "volatility": volatility,
            "reversal": reversal,
            "multi_factor": composite,
            "volume": volumes if volumes is not None else pd.DataFrame(index=closes.index, columns=closes.columns),
        }

    # ---- 信号生成 ----
    def collect_signals(self, as_of: int) -> List[Signal]:
        signals: List[Signal] = []
        for agent in self.agents:
            try:
                sigs = agent.generate_signals(as_of, self.panels)
            except Exception as e:  # noqa: BLE001
                log.warning("Agent %s 生成信号失败: %s", agent.id, e)
                continue
            for s in sigs:
                s.timestamp = self.panels["closes"].index[as_of]
                signals.append(s)
                self.signals_log.append(s)
                self.bus.publish(TOPIC_SIGNAL, s)
        return signals

    # ---- 目标权重聚合 ----
    def build_target_weights(self, signals: List[Signal], prices: pd.Series):
        """返回 (目标权重 dict, 每只标的的主导 Agent dict)，用于盈亏归因。"""
        cfg = self.cfg.risk
        raw: Dict[str, float] = defaultdict(float)
        contrib: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for sig in signals:
            c = self.alloc_map.get(sig.agent_id, 0.0) * sig.signed_strength()
            raw[sig.symbol] += c
            contrib[sig.symbol][sig.agent_id] += c

        targets: Dict[str, float] = {}
        for sym, r in raw.items():
            if not cfg.allow_short and r < 0:
                r = 0.0
            cap = cfg.max_position_pct
            if cfg.allow_short:
                targets[sym] = max(-cap, min(cap, r))
            else:
                targets[sym] = min(cap, r)

        # 总多头敞口上限（熔断恢复期按 25% / 50% / 100% 分档）
        exposure_cap = self.risk.current_exposure_cap
        long_exp = sum(max(0.0, v) for v in targets.values())
        if long_exp > exposure_cap and long_exp > 0:
            scale = exposure_cap / long_exp
            targets = {s: v * scale for s, v in targets.items()}

        dominant = {sym: max(contribs, key=lambda a: abs(contribs[a]))
                    for sym, contribs in contrib.items() if contribs}
        return targets, dominant

    def build_orders(self, targets: Dict[str, float], prices: pd.Series, ts: pd.Timestamp,
                     dominant_agents: Optional[Dict[str, str]] = None,
                     min_trade_pct: float = 0.005) -> List[Order]:
        dominant_agents = dominant_agents or {}
        equity = self.portfolio.equity(prices)
        cur_w = self.portfolio.current_weights(prices)
        orders: List[Order] = []
        all_syms = set(targets) | set(cur_w)
        for sym in all_syms:
            tgt = targets.get(sym, 0.0)
            cur = cur_w.get(sym, 0.0)
            delta = tgt - cur
            if abs(delta) < min_trade_pct:
                continue
            price = prices.get(sym)
            if price is None or np.isnan(price) or price <= 0:
                continue
            qty = np.floor(abs(delta) * equity / price)
            if qty <= 0:
                continue
            side = "buy" if delta > 0 else "sell"
            orders.append(Order(symbol=sym, side=side, quantity=qty, price=price,
                                agent_id=dominant_agents.get(sym, "ai_trader"),
                                reason="rebalance", timestamp=ts))
        return orders

    # ---- 风控退出单 ----
    def get_risk_orders(self, prices: pd.Series, ts: pd.Timestamp) -> List[Order]:
        orders: List[Order] = []
        if self.risk.breaker_active:
            self.bus.publish(TOPIC_BREAKER, {"ts": ts, "msg": "熔断清仓"})
            orders.extend(self.risk.generate_breaker_orders(self.portfolio, prices, ts))
        else:
            orders.extend(self.risk.generate_risk_exit_orders(self.portfolio, prices, ts))
        return orders

    # ---- 审批 + 执行 ----
    def approve_and_execute(self, orders: List[Order], prices: pd.Series, ts: pd.Timestamp) -> List:
        fills = []
        for order in orders:
            decision = self.risk.evaluate_order(order, self.portfolio, prices, ts)
            if not decision.approved:
                self.bus.publish(TOPIC_RISK_ALERT, {"ts": ts, "symbol": order.symbol,
                                                    "side": order.side, "reason": decision.reason})
                continue
            if decision.adjusted_quantity is not None:
                order.quantity = decision.adjusted_quantity
            self.bus.publish(TOPIC_ORDER, order)
            fill = self.broker.submit_order(order, prices.get(order.symbol, np.nan), ts)
            if fill is not None:
                self.risk.on_fill(fill)
                fills.append(fill)
                self.bus.publish(TOPIC_FILL, fill)
        return fills

    # ---- 单步编排 ----
    def run_step(self, as_of: int, prices: pd.Series, ts: pd.Timestamp,
                 rebalance: bool) -> dict:
        """一个交易日的完整交易流程。prices 为当日收盘价（用于估值/生成下一日订单）。"""
        self.step_counter += 1
        info = {"ts": ts, "rebalance": rebalance, "signals": 0, "orders": 0, "fills": 0}

        # 1) 风控退出单（止损/止盈/熔断清仓）—— 每个交易日都检查
        risk_orders = self.get_risk_orders(prices, ts)
        self.approve_and_execute(risk_orders, prices, ts)

        # 2) 熔断期间不新开仓
        if self.risk.breaker_active:
            self.bus.publish(TOPIC_LOG, {"ts": ts, "level": "warn", "msg": "熔断中，跳过信号生成"})
            return info

        # 3) 仅在调仓日生成新信号
        if not rebalance:
            return info

        signals = self.collect_signals(as_of)
        info["signals"] = len(signals)
        targets = self.build_target_weights(signals, prices)
        orders = self.build_orders(targets, prices, ts)
        info["orders"] = len(orders)
        fills = self.approve_and_execute(orders, prices, ts)
        info["fills"] = len(fills)
        return info
