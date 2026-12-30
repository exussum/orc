"""An in-memory broker with a Hubitat hub on it that has every device the config names."""

import json
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

from orc_engine import model as em

import orc
from orc import model as m
from orc.dal import broker, warn_stub
from orc.dal.hub import hubitat
from orc.log import ActiveTrigger

if TYPE_CHECKING:
    from orc.dal.interfaces import Adapter, OnMessage


warn_stub("broker")

_ROOT = "hubitat/stub/devices/"
_LIGHT: dict[str, em.Value] = {
    "switch": m.OFF,
    "level": 100,
    "hue": 0,
    "saturation": 0,
    "colorTemperature": 2700,
    "colorMode": m.ColorMode.CT,
}

_devices: dict[str, _Device] = {}
_lock = threading.RLock()
_on_message: OnMessage | None = None


def register(adapter: Adapter) -> None:
    broker.register(adapter, publish)


def start(on_message: OnMessage) -> None:
    global _on_message
    _on_message = on_message
    for id in list(_devices):
        _deliver(m.Message(_ROOT + id, _document(id)))
    for adapter in broker.adapters:
        adapter.start()


def command(device: m.DeviceEnum, value: object) -> None:
    for message in broker.adapter_for(device).encode(device, value):
        publish(message)


def discover(adapter: Adapter, secrets: m.Secrets, timeout: float = 3.0) -> dict[str, tuple[str, frozenset[m.Capability]]]:
    _devices.clear()
    if adapter.topic_roots:
        for id, device in enumerate(_from_config(), 101):
            _devices[str(id)] = device
    return adapter.discover([m.Message(_ROOT + id, _document(id), retain=True) for id in _devices])


def publish(message: m.Message) -> None:
    _deliver(message)
    if message.topic.startswith(_ROOT) and "/commands/" in message.topic:
        id, _, name = message.topic.removeprefix(_ROOT).partition("/commands/")
        _change(id, _commanded(name, message.payload))


def put(id: str, attributes: dict[str, em.Value]) -> None:
    name = _devices[id].name if id in _devices else id
    _devices[id] = _Device(name, attributes)


def set_state(device: m.DeviceEnum, value: str | int | m.LightState) -> None:
    light = hubitat.light_state(device, value)
    attributes: dict[str, em.Value] = {**hubitat.hub_attributes(light), "colorMode": light.color_mode}
    _change(device.value, {name: new for name, new in attributes.items() if new is not None})


def report(status: m.Status) -> None:
    if status.attribute in m.ButtonEvent:
        _deliver(m.Message(f"{_ROOT}{status.device.id}/button", {"button": status.new, "event_type": status.attribute}))
    else:
        _change(status.device.id, {status.attribute: status.new})


def reset() -> None:
    global _on_message
    _on_message = None
    _devices.clear()


def _change(id: str, attributes: dict[str, em.Value]) -> None:
    with _lock:
        before = _devices[id].attributes
        after = {**before, **attributes}
        if after == before:
            return
        put(id, after)
    _deliver(m.Message(_ROOT + id, _document(id)))


def _deliver(message: m.Message) -> None:
    if _on_message is None:
        return
    payload = json.dumps(message.payload) if isinstance(message.payload, dict) else message.payload or ""
    trigger = ActiveTrigger.get()
    try:
        _on_message(message.topic, payload.encode())
    finally:
        ActiveTrigger.set(trigger)


def _document(id: str) -> dict[str, object]:
    device = _devices[id]
    attributes = [{"name": name, "value": str(value)} for name, value in device.attributes.items()]
    return {"id": id, "name": device.name, "attributes": attributes, "lastActivity": f"{device.last_activity:%Y-%m-%dT%H:%M:%S%z}"}


def _commanded(name: str, payload: object) -> dict[str, em.Value]:
    match name:
        case "setLevel":
            return {"switch": m.ON, "level": m.whole(payload)}
        case "setColor":
            return {"switch": m.ON, **cast("dict[str, em.Value]", payload), "colorMode": m.ColorMode.RGB}
        case "setColorTemperature":
            mireds = round(1_000_000 / m.whole(payload))  # bulbs hold whole mireds
            return {"switch": m.ON, "colorTemperature": round(1_000_000 / mireds), "colorMode": m.ColorMode.CT}
        case _:
            return {"switch": name}


@dataclass(frozen=True)
class _Device:
    name: str
    attributes: dict[str, em.Value]
    last_activity: datetime = field(default_factory=lambda: datetime.now(UTC))


class _EveryDevice(Mapping[str, tuple[str, frozenset[m.Capability]]]):
    """Parses a config as if the hub had each device it names, under the name it uses."""

    @override
    def __getitem__(self, target: str) -> tuple[str, frozenset[m.Capability]]:
        return target, frozenset()

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(())

    @override
    def __len__(self) -> int:
        return 0


def _from_config() -> list[_Device]:
    from orc.kernel.loader import parse_config

    text = (Path(orc.config.config_dir) / "config.ccfg").read_text()
    enums = parse_config(text, _EveryDevice()).enums
    # a config does not say what a light can do, so each can do everything
    lights = [_Device(light.value, dict(_LIGHT)) for light in enums.get("Light", ())]
    sensors = [_Device(sensor.value, _sensor(sensor.name)) for sensor in enums.get("Sensor", ())]
    buttons = [_Device(button.value, {}) for button in enums.get("Button", ())]
    return [*lights, *sensors, *buttons]


def _sensor(name: str) -> dict[str, em.Value]:
    if "TEMP" in name:
        return {"temperature": 72.5, "humidity": 45}
    elif "DOOR" in name or "CONTACT" in name:
        return {"contact": "closed", "battery": 100}
    return {"motion": "inactive", "battery": 98}
