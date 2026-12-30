from collections import defaultdict
from collections.abc import Callable, Sequence
from typing import cast

from orc import model as m

_states: defaultdict[str, m.AcState] = defaultdict(lambda: m.AcState(power=m.OFF))
_publish: Callable[[m.Message], None] = lambda message: None  # noqa: E731


def set_state(device: m.DeviceEnum, value: m.AcState, source: m.Source = m.Source.EXTERNAL) -> None:
    old = _states[device.value]
    new = _states[device.value] = m.AcState.from_attributes(
        old.attributes() | {name: given for name, given in value.attributes().items() if given is not None}
    )
    if not m.fuzzy_eq(old, new):
        report: dict[str, object] = {"old": old.attributes(), "new": new.attributes(), "source": source}
        _publish(m.Message(f"clip/{device.value}", report))


def reset() -> None:
    _states.clear()


class Thinq:
    topic_roots: tuple[str, ...] = ("clip", "lime")
    device_types: tuple[str, ...] = ("AC",)

    def __init__(self, names: dict[str, str], tap: Callable[[str, dict[str, object]], None] | None = None) -> None:
        self._names = names

    def attach(self, publish: Callable[[m.Message], None]) -> None:
        global _publish
        _publish = publish

    def start(self) -> None: ...

    def discover(self, messages: Sequence[m.Message]) -> dict[str, tuple[str, frozenset[m.Capability]]]:
        return {}

    def encode(self, device: m.DeviceEnum, value: m.AcState) -> tuple[m.Message, ...]:
        set_state(device, value, m.Source.ORC)
        return ()

    def decode(self, topic: str, doc: dict[str, object]) -> tuple[m.Status, ...]:
        device = self._device(topic.partition("/")[2])
        old, new = (m.AcState.from_attributes(cast("dict[str, object]", doc[when])) for when in ("old", "new"))
        return (m.Status(device, "state", old, new, m.Source(str(doc["source"]))),)

    def snapshot(self) -> tuple[m.DeviceState, ...]:
        return tuple(m.DeviceState(self._device(id), _states[id].attributes(), None) for id in self._names)

    def fetch_state(self, device_id: str) -> m.AcState:
        return _states.get(device_id, m.AcState())

    def devices(self) -> list[str]:
        return list(_states)

    def _device(self, id: str) -> m.Device:
        return m.Device(id, self._names[id], "lg_ac")
