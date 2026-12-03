"""实盘券商适配层：Alpaca（paper / live）+ IBKR 占位实现。

设计原则
--------
- 继承 :class:`quant_system.broker.Broker` 抽象，AI 交易员与风控逻辑无需改动；
- 默认只连 Alpaca **paper** 端点；真实资金交易需要 ``paper: false`` 且
  ``allow_live_trading: true`` 双重显式开启；
- 本地未配置密钥时，工厂直接抛错并拒绝任何下单，绝不会静默发起真实委托；
- 通过纯 ``urllib`` 调用 REST API，不引入额外 SDK 依赖。

环境变量（默认名，可在 config.yaml -> broker 中改）
--------------------------------------------------
- ``ALPACA_API_KEY``    Alpaca Key ID
- ``ALPACA_SECRET_KEY`` Alpaca Secret Key
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Dict, List, Optional

import pandas as pd

from .broker import Broker, SimulatedBroker
from .config import Config
from .portfolio import Portfolio
from .types import Fill, Order, Position

log = logging.getLogger(__name__)

ALPACA_PAPER_URL = "https://paper-api.alpaca.markets"
ALPACA_LIVE_URL = "https://api.alpaca.markets"
TERMINAL_STATUS = {"filled", "canceled", "cancelled", "rejected", "expired"}


class AlpacaBroker(Broker):
    """Alpaca Markets 券商适配（默认 paper）。

    仅实现系统所需的三个接口：下单、账户快照、可用现金。
    """

    def __init__(
        self,
        portfolio: Optional[Portfolio],
        api_key: str,
        secret_key: str,
        paper: bool = True,
        base_url: str = "",
        allow_live_trading: bool = False,
        poll_timeout: float = 15.0,
    ):
        if not api_key or not secret_key:
            raise RuntimeError(
                "缺少 Alpaca 密钥：请设置 ALPACA_API_KEY / ALPACA_SECRET_KEY 环境变量。"
            )
        if not paper and not allow_live_trading:
            raise RuntimeError(
                "拒绝发起真实资金交易：paper=false 时必须同时设置 broker.allow_live_trading=true。"
            )
        self.portfolio = portfolio
        self.api_key = api_key
        self.secret_key = secret_key
        self.paper = paper
        self.base_url = base_url or (ALPACA_PAPER_URL if paper else ALPACA_LIVE_URL)
        self.poll_timeout = float(poll_timeout)

    # ---- HTTP ----
    def _request(self, method: str, path: str, payload: Optional[dict] = None) -> tuple[int, object]:
        url = f"{self.base_url}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url, data=body, method=method,
            headers={
                "APCA-API-KEY-ID": self.api_key,
                "APCA-API-SECRET-KEY": self.secret_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "multi-factor-quant-trader",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read().decode("utf-8")
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="ignore")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"message": raw[:300]}

    # ---- Broker 接口 ----
    def get_portfolio(self) -> Portfolio:
        """从 Alpaca 拉取账户与持仓，构造组合快照（只读，不修改远端）。"""
        code, acct = self._request("GET", "/v2/account")
        if code != 200 or not isinstance(acct, dict):
            raise RuntimeError(f"获取 Alpaca 账户失败 ({code}): {acct}")
        equity = float(acct.get("equity") or acct.get("cash") or 0.0)
        snap = Portfolio(equity if equity > 0 else 1.0)
        snap.cash = float(acct.get("cash", 0.0))
        snap.peak_equity = equity

        code, positions = self._request("GET", "/v2/positions")
        if code == 200 and isinstance(positions, list):
            for p in positions:
                sym = str(p.get("symbol", ""))
                if not sym:
                    continue
                snap.positions[sym] = Position(
                    symbol=sym,
                    quantity=float(p.get("qty", 0.0)),
                    avg_entry_price=float(p.get("avg_entry_price", 0.0)),
                    entry_time=None,
                    agent_id="alpaca",
                )
        return snap

    def available_cash(self) -> float:
        code, acct = self._request("GET", "/v2/account")
        if code != 200 or not isinstance(acct, dict):
            raise RuntimeError(f"获取 Alpaca 账户失败 ({code}): {acct}")
        return float(acct.get("cash", 0.0))

    def submit_order(self, order: Order, price: float, ts: pd.Timestamp) -> Optional[Fill]:
        """提交市价单，并轮询至成交（或超时/拒单）。"""
        qty = int(round(float(order.quantity)))
        if qty <= 0:
            return None
        if order.symbol in ("", None):
            return None

        payload = {
            "symbol": order.symbol,
            "qty": str(qty),
            "side": "buy" if order.side == "buy" else "sell",
            "type": "market",
            "time_in_force": "day",
        }
        code, resp = self._request("POST", "/v2/orders", payload)
        if code not in (200, 201) or not isinstance(resp, dict) or "id" not in resp:
            raise RuntimeError(f"Alpaca 下单失败 ({code}): {resp}")

        order_id = resp["id"]
        deadline = time.time() + self.poll_timeout
        last_status = resp.get("status", "new")
        filled_qty = 0.0
        fill_price = 0.0
        while time.time() < deadline:
            code, detail = self._request("GET", f"/v2/orders/{order_id}")
            if code == 200 and isinstance(detail, dict):
                last_status = str(detail.get("status", "")).lower()
                filled_qty = float(detail.get("filled_qty") or 0.0)
                fill_price = float(detail.get("filled_avg_price") or 0.0)
                if last_status in TERMINAL_STATUS:
                    break
            time.sleep(1.0)

        if last_status != "filled" or filled_qty <= 0 or fill_price <= 0:
            log.warning("Alpaca 订单未完全成交: id=%s status=%s filled=%s",
                        order_id, last_status, filled_qty)
            return None

        fill = Fill(
            symbol=order.symbol,
            side=order.side,
            quantity=filled_qty,
            price=fill_price,
            commission=0.0,  # Alpaca 股票佣金为 0
            timestamp=ts,
            order=order,
        )
        if self.portfolio is not None:
            self.portfolio.apply_fill(fill, agent_id=order.agent_id)
        return fill


class IBKRBroker(Broker):
    """IBKR 占位实现。

    真实接入需要本地运行 TWS / IB Gateway 并安装 ``ib_insync``（或 ibapi），
    本类仅保留接口骨架：任何下单动作都会抛出 :class:`NotImplementedError`，
    确保不会被误认为已接通实盘。
    """

    def __init__(self, *args, **kwargs):
        log.warning("IBKRBroker 为占位实现：需本地 TWS/IB Gateway + ib_insync，当前不可下单。")

    def get_portfolio(self) -> Portfolio:
        raise NotImplementedError("IBKR 未接通：请安装 ib_insync 并连接本地 TWS/IB Gateway 后实现。")

    def available_cash(self) -> float:
        raise NotImplementedError("IBKR 未接通：请安装 ib_insync 并连接本地 TWS/IB Gateway 后实现。")

    def submit_order(self, order: Order, price: float, ts: pd.Timestamp) -> Optional[Fill]:
        raise NotImplementedError("IBKR 未接通：已拒绝对外下单，避免误操作真实资金。")


def make_broker(cfg: Config, portfolio: Optional[Portfolio] = None) -> Broker:
    """按 config.broker.mode 构造 Broker。

    - simulated：本地模拟盘，无需任何密钥；
    - alpaca：需要 ``ALPACA_API_KEY`` / ``ALPACA_SECRET_KEY``，缺一即报错；
    - ibkr：返回占位实现，下单即抛 NotImplementedError。

    回测路径始终使用 :class:`SimulatedBroker`，不会走本工厂。
    """
    mode = str(cfg.broker.mode or "simulated").lower()
    if mode == "simulated":
        pf = portfolio if portfolio is not None else Portfolio(cfg.system.initial_capital)
        return SimulatedBroker(pf, cfg.risk)

    if mode == "alpaca":
        api_key = os.getenv(cfg.broker.api_key_env, "").strip()
        secret = os.getenv(cfg.broker.secret_key_env, "").strip()
        if not api_key or not secret:
            raise RuntimeError(
                f"未检测到 Alpaca 密钥环境变量 {cfg.broker.api_key_env} / "
                f"{cfg.broker.secret_key_env}；已拒绝发起任何真实下单。"
            )
        return AlpacaBroker(
            portfolio=portfolio,
            api_key=api_key,
            secret_key=secret,
            paper=cfg.broker.paper,
            base_url=cfg.broker.base_url,
            allow_live_trading=cfg.broker.allow_live_trading,
            poll_timeout=cfg.broker.poll_timeout_sec,
        )

    if mode == "ibkr":
        return IBKRBroker()

    raise ValueError(f"未知券商模式: {mode}（可选 simulated | alpaca | ibkr）")
