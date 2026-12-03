"""策略 Agent 层：每个 Agent 独立产出信号，AI 交易员统一收集、加权、风控、下单。

已实现的算法 Agent：
- MomentumAgent      中期动量
- MeanReversionAgent 短期均值回归
- MultiFactorAgent   多因子合成
- RotationAgent      因子轮动（根据近期因子表现动态切换风格）

新增策略只需继承 StrategyAgent 并实现 generate_signals，然后在 config.yaml 注册即可，
AI 交易员会自动纳入编排。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List

import numpy as np
import pandas as pd

from .config import AgentConfig
from .types import Signal


def _top_bottom_signals(scores: pd.Series, top_n: int, agent_id: str, reason_prefix: str) -> List[Signal]:
    """对横截面得分取前 top_n 买入、后 top_n 卖出，强度按排名递减。"""
    s = scores.dropna()
    if s.empty:
        return []
    ranked = s.sort_values(ascending=False)
    n = len(ranked)
    top_n = min(top_n, n)
    signals: List[Signal] = []
    for i, sym in enumerate(ranked.index[:top_n]):
        strength = round(1.0 - 0.4 * (i / max(top_n, 1)), 4)
        signals.append(Signal(sym, "buy", strength, agent_id, reason=f"{reason_prefix} top#{i+1} score={ranked[sym]:.3f}"))
    for i, sym in enumerate(ranked.index[-top_n:]):
        strength = round(1.0 - 0.4 * (i / max(top_n, 1)), 4)
        signals.append(Signal(sym, "sell", strength, agent_id, reason=f"{reason_prefix} bottom#{i+1} score={ranked[sym]:.3f}"))
    return signals


class StrategyAgent(ABC):
    """策略 Agent 基类。"""

    def __init__(self, cfg: AgentConfig):
        self.id = cfg.id
        self.allocation = float(cfg.allocation)
        self.top_n = int(cfg.top_n)
        self.params: Dict = dict(cfg.params)
        self.type = cfg.type

    @abstractmethod
    def generate_signals(self, as_of: int, panels: dict) -> List[Signal]:
        """根据截至 as_of（含）的因子面板生成信号。"""

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} id={self.id} alloc={self.allocation}>"


class MomentumAgent(StrategyAgent):
    def generate_signals(self, as_of: int, panels: dict) -> List[Signal]:
        scores = panels["momentum"].iloc[as_of]
        return _top_bottom_signals(scores, self.top_n, self.id, "momentum")


class MeanReversionAgent(StrategyAgent):
    def generate_signals(self, as_of: int, panels: dict) -> List[Signal]:
        scores = panels["reversal"].iloc[as_of]
        return _top_bottom_signals(scores, self.top_n, self.id, "reversal")


class MultiFactorAgent(StrategyAgent):
    def generate_signals(self, as_of: int, panels: dict) -> List[Signal]:
        scores = panels["multi_factor"].iloc[as_of]
        return _top_bottom_signals(scores, self.top_n, self.id, "multifactor")


class RotationAgent(StrategyAgent):
    """因子轮动：比较各因子近期多空收益，选择近期最强因子的信号。"""

    FACTOR_STYLES = ("momentum", "volatility", "reversal")

    def _factor_perf(self, score_panel: pd.DataFrame, returns: pd.DataFrame, as_of: int, lookback: int) -> float:
        start = max(0, as_of - lookback)
        if as_of - start < 5:
            return 0.0
        perf = 0.0
        count = 0
        for t in range(start + 1, as_of + 1):
            sc = score_panel.iloc[t - 1].dropna()  # 用 t-1 的因子预测 t 的收益
            ret = returns.iloc[t]
            if sc.empty or ret.dropna().empty:
                continue
            sc = sc.reindex(ret.index).dropna()
            if len(sc) < 4:
                continue
            cutoff = len(sc) // 4 or 1
            top = sc.sort_values(ascending=False).index[:cutoff]
            bottom = sc.sort_values(ascending=True).index[:cutoff]
            ls = ret.reindex(top).mean() - ret.reindex(bottom).mean()
            if not np.isnan(ls):
                perf += ls
                count += 1
        return perf / count if count else 0.0

    def generate_signals(self, as_of: int, panels: dict) -> List[Signal]:
        lookback = int(self.params.get("rotation_lookback", 30))
        returns = panels["returns"]
        perfs = {f: self._factor_perf(panels[f], returns, as_of, lookback) for f in self.FACTOR_STYLES}
        best = max(perfs, key=perfs.get)
        scores = panels[best].iloc[as_of]
        return _top_bottom_signals(scores, self.top_n, self.id, f"rotation[{best}] perf={perfs[best]:.4f}")


AGENT_REGISTRY = {
    "momentum": MomentumAgent,
    "mean_reversion": MeanReversionAgent,
    "multi_factor": MultiFactorAgent,
    "rotation": RotationAgent,
}


def build_agent(cfg: AgentConfig) -> StrategyAgent:
    cls = AGENT_REGISTRY.get(cfg.type)
    if cls is None:
        raise ValueError(f"未知策略类型: {cfg.type}")
    return cls(cfg)
