"""A broker with a hub on it, both in memory. The hub has every light, sensor and button the config names, and every
command works: the device changes, and the hub publishes its new document, as Hubitat does. An adapter gets back what it
publishes, as it would from a real broker. ``set_state`` (a light) and ``report`` (a sensor or button) are what happens outside orc;
``put``, before ``start``, is what orc finds when it connects.
"""

import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

import orc
from orc import model as m
from orc.dal import broker, warn_stub
from orc.dal.hub import hubitat
from orc.log import ActiveTrigger

if TYPE_CHECKING:
    from orc.dal.interfaces import Adapter, OnMessage

REQUIRED_SECRETS: dict[str, Callable[[str], Any]] = {}

warn_stub("broker")

_ROOT = "hubitat/stub/devices/"
_LIGHT: dict[str, Any] = {"switch": m.OFF, "level": 100, "hue": 0, "saturation": 0, "colorTemperature": 2700, "colorMode": m.ColorMode.CT}

_devices: dict[str, dict[str, Any]] = {}  # device id -> its attributes
_lock = threading.RLock()
_on_message: OnMessage | None = None


def register(adapter: Adapter) -> None:
    broker.register(adapter, publish)


def start(on_message: OnMessage) -> None:
    global _on_message
    _on_message = on_message
    for id in list(_devices):  # a hub's documents are retained, so a new subscriber gets them all
        _deliver(m.Message(_ROOT + id, _document(id)))
    for adapter in broker.adapters:
        adapter.start()


def command(device: m.DeviceEnum, value: Any) -> None:
    for message in broker.adapter_for(device).encode(device, value):
        publish(message)


def discover(adapter: Adapter, secrets: m.Secrets, timeout: float = 3.0) -> dict[str, tuple[str, frozenset[m.Capability]]]:
    _devices.clear()
    if adapter.namespaces:
        _devices.update(_from_config())
    return adapter.discover([m.Message(_ROOT + id, _document(id), retain=True) for id in _devices])


def publish(message: m.Message) -> None:
    """Delivers a message to orc, after the hub acts on it if it is a command."""
    _deliver(message)
    if message.topic.startswith(_ROOT) and "/commands/" in message.topic:
        id, _, name = message.topic.removeprefix(_ROOT).partition("/commands/")
        _change(id, _commanded(name, message.payload))


def put(id: str, attributes: dict[str, Any]) -> None:
    """The device has exactly these attributes when orc connects."""
    _devices[id] = attributes


def set_state(device: m.DeviceEnum, value: str | int | m.LightState) -> None:
    """Someone sets the light by hand. The value is one orc could command."""
    light = hubitat.light_state(device, value)
    attributes = {**hubitat.hub_attributes(light), "colorMode": light.color_mode}
    _change(device.value, {name: new for name, new in attributes.items() if new is not None})


def report(status: m.Status) -> None:
    """The sensor or button now says this: a reading, or the number of the button that was pressed."""
    if status.attribute in m.ButtonEvent:
        _deliver(m.Message(f"{_ROOT}{status.device.id}/button", {"button": status.new, "event_type": status.attribute}))
    else:
        _change(status.device.id, {status.attribute: status.new})


def reset() -> None:
    global _on_message
    _on_message = None
    _devices.clear()


def _change(id: str, attributes: dict[str, Any]) -> None:
    """The device now has these attributes too. The hub says so only if something changed."""
    with _lock:
        before = _devices[id]
        _devices[id] = {**before, **attributes}
    if _devices[id] != before:
        _deliver(m.Message(_ROOT + id, _document(id)))


def _deliver(message: m.Message) -> None:
    if _on_message is None:
        return
    payload = json.dumps(message.payload) if isinstance(message.payload, dict) else message.payload or ""
    trigger = ActiveTrigger.get()  # a real broker delivers on its own thread, so the sender's trigger is not touched
    try:
        _on_message(message.topic, payload.encode())
    finally:
        ActiveTrigger.set(trigger)


def _document(id: str) -> dict[str, Any]:
    attributes = [{"name": name, "value": str(value)} for name, value in _devices[id].items()]  # Hubitat sends numbers as text too
    return {"id": id, "name": id, "attributes": attributes, "lastActivity": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%S%z}"}


def _commanded(name: str, payload: Any) -> dict[str, Any]:
    match name:
        case "setLevel":
            return {"switch": m.ON, "level": int(payload)}
        case "setColor":
            return {"switch": m.ON, **payload, "colorMode": m.ColorMode.RGB}
        case "setColorTemperature":
            return {"switch": m.ON, "colorTemperature": int(payload), "colorMode": m.ColorMode.CT}
        case _:
            return {"switch": name}


class _EveryDevice(dict[str, tuple[str, frozenset[m.Capability]]]):
    """Parses a config as if the hub had each device it names, under the name it uses."""

    def __bool__(self) -> bool:
        return True

    @override
    def __contains__(self, target: object) -> bool:
        return True

    @override
    def get(self, target: str, default: Any = None) -> Any:
        return target, frozenset()


def _from_config() -> dict[str, dict[str, Any]]:
    from orc.kernel.loader import parse_config

    text = (Path(orc.config.config_dir) / "config.ccfg").read_text()
    enums = parse_config(text, _EveryDevice()).enums
    # a config does not say what a light can do, so each can do everything
    lights = {light.value: dict(_LIGHT) for light in enums.get("Light", ())}
    sensors = {sensor.value: _sensor(sensor.name) for sensor in enums.get("Sensor", ())}
    return {**lights, **sensors, **{button.value: {} for button in enums.get("Button", ())}}


def _sensor(name: str) -> dict[str, Any]:
    if "TEMP" in name:
        return {"temperature": 72.5, "humidity": 45}
    elif "DOOR" in name or "CONTACT" in name:
        return {"contact": "closed", "battery": 100}
    return {"motion": "inactive", "battery": 98}
