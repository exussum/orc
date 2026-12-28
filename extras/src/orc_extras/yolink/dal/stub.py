from collections.abc import Sequence
from typing import Any

from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.yolink.dal.interfaces import ConnectionCallback, ReportCallback

SENSORS = {"Leak": {"state": ("normal", "alert"), "battery": (0, 1, 2, 3, 4)}}  # what ``report`` takes
_FULL = {"state": "normal", "battery": 4}

_sensors: dict[str, dict[str, Any]] = {}  # device id -> what it says; one not here is dry, on a full battery
_on_report: ReportCallback = lambda device_id, data: None  # noqa: E731


def report(status: m.Status) -> None:
    """The sensor now says this. Before orc connects, it is what orc finds."""
    device_id, said = status.device.id, {status.attribute: status.new}
    _sensors[device_id] = {**_sensors.get(device_id, _FULL), **said}
    trigger = ActiveTrigger.get()  # YoLink reports on its own thread, so the sender's trigger is not touched
    ActiveTrigger.set(m.Broker(device_id, origin="yolink", log_source=m.LogSource.PLUGIN))
    try:
        _on_report(device_id, said)
    finally:
        ActiveTrigger.set(trigger)


def reset() -> None:
    _sensors.clear()


def authenticate(secrets: m.Secrets, timeout: int) -> tuple[str, int]:
    return "stub-token", 10**9


def fetch_leak_states(access_token: str, device_ids: Sequence[str], timeout: int) -> dict[str, Any]:
    return {device_id: {"online": True, "state": _sensors.get(device_id, _FULL)} for device_id in device_ids}


def connect(access_token: str, on_connection: ConnectionCallback, on_report: ReportCallback, timeout: int) -> _Session:
    global _on_report
    _on_report = on_report
    ActiveTrigger.set(m.Broker("connection", origin="yolink", log_source=m.LogSource.PLUGIN))
    on_connection(True)
    return _Session()


class _Session:
    def close(self) -> None:
        pass
