"""因子库：动量 / 低波动 / 反转 / 流动性 + 多因子合成。

所有因子返回与收盘价面板同形的「得分面板」（index=交易日，columns=标的），
得分越高代表越具吸引力。为避免未来函数，因子统一在 t 日使用 t-1 及之前数据。
"""

from __future__ import annotations

from typing import List, Optional, Sequence

import numpy as np
import pandas as pd


def zscore(panel: pd.DataFrame) -> pd.DataFrame:
    """横截面标准化：每行（每个交易日）对所有标的做 z-score。"""
    mean = panel.mean(axis=1)
    std = panel.std(axis=1).replace(0, np.nan)
    return panel.sub(mean, axis=0).div(std, axis=0)


def rank_pct(panel: pd.DataFrame) -> pd.DataFrame:
    """横截面百分位排名 [0,1]，越高越好。"""
    return panel.rank(axis=1, pct=True)


class Factor:
    name: str = "factor"

    def __init__(self, lookback: int = 20):
        self.lookback = lookback

    def compute(self, closes: pd.DataFrame, volumes: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        raise NotImplementedError


class MomentumFactor(Factor):
    """中期动量：过去 lookback 日收益率（跳过最近 1 日，规避短期反转）。"""

    name = "momentum"

    def compute(self, closes: pd.DataFrame, volumes=None) -> pd.DataFrame:
        return closes.pct_change(self.lookback).shift(1)


class VolatilityFactor(Factor):
    """低波动因子：取负的已实现波动率，低波动得分更高。"""

    name = "volatility"

    def compute(self, closes: pd.DataFrame, volumes=None) -> pd.DataFrame:
        rets = closes.pct_change()
        return -rets.rolling(self.lookback).std().shift(1)


class ReversalFactor(Factor):
    """短期反转：负的短期收益率，超跌反弹标的得分更高。"""

    name = "reversal"

    def __init__(self, lookback: int = 5):
        super().__init__(lookback)

    def compute(self, closes: pd.DataFrame, volumes=None) -> pd.DataFrame:
        return -closes.pct_change(self.lookback).shift(1)


class LiquidityFactor(Factor):
    """流动性因子：成交量滚动均值的横截面百分位，越高越好。"""

    name = "liquidity"

    def compute(self, closes: pd.DataFrame, volumes: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        if volumes is None or volumes.empty:
            return pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
        vol = volumes.reindex(columns=closes.columns)
        return rank_pct(vol.rolling(self.lookback).mean()).shift(1)


# 因子注册表
FACTORY = {
    "momentum": MomentumFactor,
    "volatility": VolatilityFactor,
    "reversal": ReversalFactor,
    "liquidity": LiquidityFactor,
}


def build_factor(name: str, lookback: Optional[int] = None) -> Factor:
    cls = FACTORY[name]
    return cls(lookback) if lookback is not None else cls()


class MultiFactorComposite:
    """多因子合成：对各因子横截面 z-score 后按权重加权求和。"""

    def __init__(self, factor_names: Sequence[str], weights: Optional[Sequence[float]] = None,
                 lookbacks: Optional[dict] = None):
        self.factor_names = list(factor_names)
        self.weights = list(weights) if weights else [1.0 / len(self.factor_names)] * len(self.factor_names)
        self.lookbacks = lookbacks or {}
        self.factors: List[Factor] = []
        for fn in self.factor_names:
            lb = self.lookbacks.get(fn)
            self.factors.append(build_factor(fn, lb))

    def compute(self, closes: pd.DataFrame, volumes: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        panels = []
        for f in self.factors:
            panels.append(zscore(f.compute(closes, volumes)))
        out = sum(w * p for w, p in zip(self.weights, panels))
        return out
