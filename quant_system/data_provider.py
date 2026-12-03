"""数据层：抽象 DataProvider + Yahoo 行情 + 合成行情（离线回退）。

设计目标：
- 统一返回 OHLCV DataFrame（列名小写：open/high/low/close/volume），索引为交易日。
- Yahoo 不可用（无网络/限流）时自动回退到确定性合成行情，保证系统随时可运行。
- 预留实盘数据源扩展点：新增 DataProvider 子类即可。
"""

from __future__ import annotations

import hashlib
import logging
from abc import ABC, abstractmethod
from typing import Dict, Optional

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

OHLCV = ["open", "high", "low", "close", "volume"]


class DataProvider(ABC):
    """行情数据提供者抽象基类。"""

    name: str = "base"

    @property
    def source_name(self) -> str:
        return self.name

    @abstractmethod
    def get_bars(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """返回单只标的的 OHLCV，索引为 DatetimeIndex（升序）。"""

    def get_panel(self, symbols, start: str, end: str) -> Dict[str, pd.DataFrame]:
        panel: Dict[str, pd.DataFrame] = {}
        for s in symbols:
            try:
                df = self.get_bars(s, start, end)
                if df is not None and not df.empty:
                    panel[s] = df
            except Exception as e:  # noqa: BLE001
                log.warning("获取 %s 行情失败: %s", s, e)
        return panel

    def get_close_panel(self, symbols, start: str, end: str) -> pd.DataFrame:
        panel = self.get_panel(symbols, start, end)
        closes = pd.DataFrame({s: df["close"] for s, df in panel.items()})
        closes = closes.dropna(how="all").sort_index()
        closes.columns = list(closes.columns)
        return closes

    def get_volume_panel(self, symbols, start: str, end: str) -> pd.DataFrame:
        panel = self.get_panel(symbols, start, end)
        vol = pd.DataFrame({s: df["volume"] for s, df in panel.items()})
        return vol.dropna(how="all").sort_index()


class YahooDataProvider(DataProvider):
    """通过 yfinance 获取美股历史/实时行情。"""

    name = "yahoo"

    def get_bars(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        import yfinance as yf  # 延迟导入，避免无网络环境启动即失败

        df = yf.download(
            symbol,
            start=start,
            end=end,
            interval="1d",
            auto_adjust=True,
            progress=False,
        )
        if df is None or df.empty:
            raise ValueError(f"yfinance 未返回 {symbol} 的数据")

        # 兼容 yfinance 多级别列：取字段层（open/high/low/close/volume）
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns={c: str(c).lower() for c in df.columns})
        cols = [c for c in OHLCV if c in df.columns]
        if "close" not in cols:
            raise ValueError(f"{symbol} 数据缺少 close 列")
        df = df[cols].copy()
        df.index = pd.to_datetime(df.index)
        df = df[~df.index.duplicated(keep="last")].sort_index()
        # 前向填充少量缺失值
        df = df.ffill()
        return df


class SyntheticDataProvider(DataProvider):
    """确定性合成行情（几何布朗运动），用于离线/无网络时保证系统可运行。"""

    name = "synthetic"

    def __init__(self, seed: int = 42):
        self.seed = seed

    def _seed_for(self, symbol: str) -> int:
        h = hashlib.md5(symbol.encode()).hexdigest()
        return self.seed + int(h[:6], 16) % 100000

    def get_bars(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        rng = np.random.default_rng(self._seed_for(symbol))
        idx = pd.bdate_range(start=start, end=end)
        n = max(len(idx), 30)
        idx = pd.bdate_range(end=end, periods=n)
        # 不同标的不同漂移/波动，模拟截面差异
        drift = rng.uniform(0.0003, 0.0009)
        vol = rng.uniform(0.012, 0.028)
        rets = rng.normal(drift, vol, n)
        close = 100.0 * np.exp(np.cumsum(rets))
        # 用日内波动构造 OHLC
        intraday = rng.uniform(0.005, 0.02, n)
        high = close * (1 + intraday)
        low = close * (1 - intraday)
        open_ = np.concatenate([[close[0] * (1 + rng.uniform(-0.01, 0.01))], close[:-1]])
        volume = rng.integers(1_000_000, 10_000_000, n).astype(float)
        df = pd.DataFrame(
            {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
            index=idx,
        )
        df.index.name = "Date"
        return df.sort_index()


class RobustDataProvider(DataProvider):
    """优先主数据源，整体失败时回退到合成数据。"""

    def __init__(self, primary: DataProvider, fallback: Optional[DataProvider] = None):
        self.primary = primary
        self.fallback = fallback or SyntheticDataProvider()
        self._failed = False

    @property
    def source_name(self) -> str:
        return f"{self.fallback.name}(回退)" if self._failed else self.primary.name

    def get_bars(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        if self._failed:
            return self.fallback.get_bars(symbol, start, end)
        try:
            return self.primary.get_bars(symbol, start, end)
        except Exception as e:  # noqa: BLE001
            log.warning("主数据源失败，回退到合成行情: %s", e)
            self._failed = True
            return self.fallback.get_bars(symbol, start, end)


def make_provider(provider_name: str) -> DataProvider:
    if provider_name == "synthetic":
        return SyntheticDataProvider()
    return RobustDataProvider(YahooDataProvider(), SyntheticDataProvider())
