"""ACs that do as they are told: a command works at once, and the AC reports the change through the broker, as a real one does."""

from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from typing import Any

from orc import model as m

DEVICE_TYPES = ("AC",)  # the devices ``set_state`` changes

_states: dict[str, m.AcState] = {}  # device id -> its state; one not here is off
_publish: Callable[[m.Message], None] = lambda message: None  # noqa: E731


def set_state(device: m.DeviceEnum, value: m.AcState, source: m.Source = m.Source.EXTERNAL) -> None:
    """Someone sets the AC by hand. It keeps what the value leaves unsaid."""
    old = _states.get(device.value, m.AcState(power=m.OFF))
    new = _states[device.value] = replace(old, **{name: given for name, given in asdict(value).items() if given is not None})
    if asdict(old) != asdict(new):
        _publish(m.Message(f"clip/{device.value}", {"old": asdict(old), "new": asdict(new), "source": source}))


def reset() -> None:
    _states.clear()


class Thinq:
    namespaces: tuple[str, ...] = ("clip", "lime")
    device_types: tuple[str, ...] = DEVICE_TYPES

    def __init__(self, names: dict[str, str], tap: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self._names = names  # device id -> display name

    def attach(self, publish: Callable[[m.Message], None]) -> None:
        global _publish
        _publish = publish

    def start(self) -> None: ...

    def discover(self, messages: Sequence[m.Message]) -> dict[str, tuple[str, frozenset[m.Capability]]]:
        return {}

    def encode(self, device: m.DeviceEnum, value: m.AcState) -> tuple[m.Message, ...]:
        set_state(device, value, m.Source.ORC)
        return ()

    def decode(self, topic: str, doc: dict[str, Any]) -> tuple[m.Status, ...]:
        device = self._device(topic.partition("/")[2])
        return (m.Status(device, "state", m.AcState(**doc["old"]), m.AcState(**doc["new"]), m.Source(doc["source"])),)

    def snapshot(self) -> tuple[m.DeviceState, ...]:
        off = m.AcState(power=m.OFF)
        return tuple(m.DeviceState(self._device(id), asdict(_states.get(id, off)), None) for id in self._names)

    def fetch_state(self, device_id: str) -> m.AcState:
        return _states.get(device_id, m.AcState())

    def devices(self) -> list[str]:
        return list(_states)

    def default_device(self) -> str | None:
        return next(reversed(_states), None)

    def _device(self, id: str) -> m.Device:
        return m.Device(id, self._names[id], "lg_ac")
