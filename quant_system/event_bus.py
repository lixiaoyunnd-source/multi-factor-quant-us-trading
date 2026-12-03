"""事件总线：解耦各 Agent / AI 交易员 / Broker / 风控之间的通信。

所有关键事件（信号/订单/成交/风控告警/熔断）都发布到总线，
可视化看板可订阅并实时展示，也便于后续接入日志或实盘通知。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Callable, Dict, List

TOPIC_SIGNAL = "signal"
TOPIC_ORDER = "order"
TOPIC_FILL = "fill"
TOPIC_RISK_ALERT = "risk_alert"
TOPIC_BREAKER = "breaker"
TOPIC_BAR = "bar"
TOPIC_LOG = "log"


class EventBus:
    def __init__(self):
        self._subscribers: Dict[str, List[Callable[[Any], None]]] = defaultdict(list)
        self.history: List[dict] = []  # 最近事件，供看板展示

    def subscribe(self, topic: str, handler: Callable[[Any], None]) -> None:
        self._subscribers[topic].append(handler)

    def publish(self, topic: str, event: Any) -> None:
        record = {"topic": topic, "event": event}
        self.history.append(record)
        if len(self.history) > 5000:
            self.history = self.history[-5000:]
        for handler in list(self._subscribers.get(topic, [])):
            try:
                handler(event)
            except Exception:  # noqa: BLE001
                pass  # 订阅者异常不影响主流程

    def recent(self, topic: str, n: int = 100) -> List[dict]:
        return [r for r in self.history if r["topic"] == topic][-n:]
