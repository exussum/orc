import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from orc import model as m
from orc.log import ActiveThread, ActiveTrigger

if TYPE_CHECKING:
    from orc.dal.interfaces import Adapter

_log = logging.getLogger(__name__)

adapters: list[Adapter] = []
status_listeners: list[Callable[[m.Status], None]] = []


def register(adapter: Adapter, publish: Callable[[m.Message], None]) -> None:
    for other in adapters:
        if taken := set(other.topic_roots) & set(adapter.topic_roots) or set(other.device_types) & set(adapter.device_types):
            raise ValueError(f"mqtt: {', '.join(sorted(taken))} already handled by {type(other).__name__}")
    adapters.append(adapter)
    adapter.attach(publish)


def add_status_listener(fn: Callable[[m.Status], None]) -> None:
    status_listeners.append(fn)


def snapshot() -> list[m.DeviceState]:
    return [state for adapter in adapters for state in adapter.snapshot()]


def adapter_for(device: m.DeviceEnum) -> Adapter:
    adapter = next((c for c in adapters if device.kind in c.device_types), None)
    if adapter is None:
        raise LookupError(f"mqtt: no adapter speaks for `{device.kind}`")
    return adapter


def receive(topic: str, payload: bytes) -> None:
    root = topic.split("/", 1)[0]
    adapter = next((c for c in adapters if root in c.topic_roots), None)
    if adapter is None:
        return
    try:
        statuses = adapter.decode(topic, parse(payload))
    except Exception:
        _log.exception("mqtt: message handling failed for %s", topic)
        return
    trigger = m.Broker(topic, origin="mqtt", log_source=m.LogSource.EXTERNAL)
    for status in statuses:
        with ActiveThread.fresh():
            ActiveTrigger.set(replace(trigger, name=status.device.id, origin=status.device.source))
            _fire(status_listeners, topic, status)


def parse(payload: bytes) -> dict[str, object]:
    try:
        doc: object = json.loads(payload.rstrip(b"\x00") or b"{}")
    except ValueError:
        return {}
    return cast("dict[str, object]", doc) if isinstance(doc, dict) else {}


def _fire(listeners: Sequence[m.Listener], topic: str, status: m.Status) -> None:
    for listener in list(listeners):
        try:
            listener(status)
        except Exception:
            _log.exception("mqtt: listener failed for %s", topic)
