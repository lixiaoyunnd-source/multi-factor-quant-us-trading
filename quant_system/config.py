"""配置加载：把 config.yaml 解析为带默认值的强类型配置对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

import yaml


def _get(d: Dict[str, Any], key: str, default: Any) -> Any:
    return d.get(key, default) if isinstance(d, dict) else default


@dataclass
class SystemConfig:
    name: str = "Multi-Factor US Stock Trading System"
    initial_capital: float = 100000.0
    base_currency: str = "USD"


@dataclass
class DataConfig:
    provider: str = "yahoo"
    universe: List[str] = field(default_factory=list)
    benchmark: str = "SPY"
    start: str = "2023-01-01"
    end: str = "2024-12-31"
    interval: str = "1d"


@dataclass
class RiskConfig:
    max_drawdown_pct: float = 0.01
    breaker_cooldown_days: int = 5
    recovery_stage_days: int = 5
    stop_cooldown_days: int = 5
    max_trade_risk_pct: float = 0.01
    max_position_pct: float = 0.15
    max_total_exposure: float = 1.0
    max_open_positions: int = 10
    stop_loss_pct: float = 0.05
    take_profit_pct: float = 0.10
    allow_short: bool = False
    commission_pct: float = 0.0005
    slippage_pct: float = 0.0005


@dataclass
class FactorsConfig:
    momentum_lookback: int = 20
    volatility_lookback: int = 20
    reversal_lookback: int = 5


@dataclass
class AgentConfig:
    id: str
    enabled: bool = True
    type: str = "momentum"
    allocation: float = 0.25
    top_n: int = 3
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass
class BacktestConfig:
    start: str = "2023-01-01"
    end: str = "2024-12-31"
    rebalance: str = "5d"


@dataclass
class BrokerConfig:
    """券商执行配置。回测始终走 simulated；实盘仅在显式配置时启用。"""

    mode: str = "simulated"          # simulated | alpaca | ibkr
    paper: bool = True               # Alpaca 是否使用 paper 端点
    api_key_env: str = "ALPACA_API_KEY"
    secret_key_env: str = "ALPACA_SECRET_KEY"
    base_url: str = ""               # 留空则按 paper 自动选择端点
    allow_live_trading: bool = False  # 真实资金交易总开关（paper=false 时必须显式开启）
    poll_timeout_sec: float = 15.0   # 实盘订单成交轮询超时


@dataclass
class Config:
    system: SystemConfig
    data: DataConfig
    risk: RiskConfig
    factors: FactorsConfig
    agents: List[AgentConfig]
    backtest: BacktestConfig
    broker: BrokerConfig = field(default_factory=BrokerConfig)

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        path = Path(path)
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

        sys_raw = _get(raw, "system", {})
        data_raw = _get(raw, "data", {})
        risk_raw = _get(raw, "risk", {})
        fac_raw = _get(raw, "factors", {})
        bt_raw = _get(raw, "backtest", {})
        broker_raw = _get(raw, "broker", {})

        agents: List[AgentConfig] = []
        for a in _get(raw, "agents", []) or []:
            known = {"id", "enabled", "type", "allocation", "top_n"}
            params = {k: v for k, v in a.items() if k not in known}
            agents.append(
                AgentConfig(
                    id=a["id"],
                    enabled=_get(a, "enabled", True),
                    type=a.get("type", "momentum"),
                    allocation=float(a.get("allocation", 0.25)),
                    top_n=int(a.get("top_n", 3)),
                    params=params,
                )
            )

        return cls(
            system=SystemConfig(
                name=sys_raw.get("name", "Multi-Factor US Stock Trading System"),
                initial_capital=float(sys_raw.get("initial_capital", 100000.0)),
                base_currency=sys_raw.get("base_currency", "USD"),
            ),
            data=DataConfig(
                provider=data_raw.get("provider", "yahoo"),
                universe=list(data_raw.get("universe", []) or []),
                benchmark=data_raw.get("benchmark", "SPY"),
                start=data_raw.get("start", "2023-01-01"),
                end=data_raw.get("end", "2024-12-31"),
                interval=data_raw.get("interval", "1d"),
            ),
            risk=RiskConfig(
                max_drawdown_pct=float(risk_raw.get("max_drawdown_pct", 0.01)),
                breaker_cooldown_days=int(risk_raw.get("breaker_cooldown_days", 5)),
                recovery_stage_days=int(risk_raw.get("recovery_stage_days", 5)),
                stop_cooldown_days=int(risk_raw.get("stop_cooldown_days", 5)),
                max_trade_risk_pct=float(risk_raw.get("max_trade_risk_pct", 0.01)),
                max_position_pct=float(risk_raw.get("max_position_pct", 0.15)),
                max_total_exposure=float(risk_raw.get("max_total_exposure", 1.0)),
                max_open_positions=int(risk_raw.get("max_open_positions", 10)),
                stop_loss_pct=float(risk_raw.get("stop_loss_pct", 0.05)),
                take_profit_pct=float(risk_raw.get("take_profit_pct", 0.10)),
                allow_short=bool(risk_raw.get("allow_short", False)),
                commission_pct=float(risk_raw.get("commission_pct", 0.0005)),
                slippage_pct=float(risk_raw.get("slippage_pct", 0.0005)),
            ),
            factors=FactorsConfig(
                momentum_lookback=int(fac_raw.get("momentum_lookback", 20)),
                volatility_lookback=int(fac_raw.get("volatility_lookback", 20)),
                reversal_lookback=int(fac_raw.get("reversal_lookback", 5)),
            ),
            agents=agents,
            backtest=BacktestConfig(
                start=bt_raw.get("start", "2023-01-01"),
                end=bt_raw.get("end", "2024-12-31"),
                rebalance=bt_raw.get("rebalance", "5d"),
            ),
            broker=BrokerConfig(
                mode=str(broker_raw.get("mode", "simulated")).lower(),
                paper=bool(broker_raw.get("paper", True)),
                api_key_env=broker_raw.get("api_key_env", "ALPACA_API_KEY"),
                secret_key_env=broker_raw.get("secret_key_env", "ALPACA_SECRET_KEY"),
                base_url=broker_raw.get("base_url", ""),
                allow_live_trading=bool(broker_raw.get("allow_live_trading", False)),
                poll_timeout_sec=float(broker_raw.get("poll_timeout_sec", 15.0)),
            ),
        )

    def enabled_agents(self) -> List[AgentConfig]:
        return [a for a in self.agents if a.enabled]
