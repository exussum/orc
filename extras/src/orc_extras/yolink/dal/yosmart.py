import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from typing import NotRequired, TypedDict, cast

import paho.mqtt.client as mqtt
import requests
from orc_engine import model as em
from paho.mqtt.reasoncodes import ReasonCode

from orc import model as m
from orc.collections import LockedDict

_READINGS = ("state", "online", "battery", "interval")
_FULL_BATTERY = 4

_AUTH_URL = "https://api.yosmart.com/open/yolink/token"
_API_URL = "https://api.yosmart.com/open/yolink/v2/api"
_MQTT_HOST = "api.yosmart.com"
_MQTT_PORT = 8003

_FLAP_WINDOW_SEC = 60
_FLAP_THRESHOLD = 3

_log = logging.getLogger(__name__)


class Source(m.SourceEnum):
    YOLINK = "yolink"


class _Token(TypedDict):
    access_token: str
    expires_in: NotRequired[int]


class _Listed(TypedDict):
    deviceId: str
    token: str


class _Devices(TypedDict):
    devices: list[_Listed]


class _Home(TypedDict):
    id: str


class Reading(TypedDict):
    state: dict[str, em.Value]
    online: NotRequired[bool]


class _Reply(TypedDict):
    data: object


class YoLink:
    topic_roots: tuple[str, ...] = ("yl-home",)
    device_types: tuple[str, ...] = ("Leak",)

    def __init__(self, ctx: m.AppContext, on_connection: Callable[[bool], None]) -> None:
        self._ctx = ctx
        self._on_connection = on_connection
        names = {leak.value: leak.label or leak.name for leak in ctx.config.devices.Leak}
        self._states = LockedDict({id: m.DeviceState(m.Device(id, name, Source.YOLINK), {}, None) for id, name in names.items()})

    def attach(self, publish: Callable[[m.Message], None]) -> None: ...

    def start(self) -> None:
        self._ctx.scheduler.service(partial(_run, self._ctx, self._on_connection), name="yolink-mqtt")

    def discover(self, messages: Sequence[m.Message]) -> dict[str, tuple[str, frozenset[m.Capability]]]:
        return {}

    def encode(self, device: m.DeviceEnum, command: object) -> tuple[m.Message, ...]:
        return ()

    def decode(self, topic: str, doc: dict[str, object]) -> tuple[m.Status, ...]:
        state = self._states.get(topic.split("/")[2])
        if state is None:
            return ()
        data = cast("dict[str, em.Value] | None", doc.get("data"))
        if not data:
            return ()
        said = {reading: data[reading] for reading in _READINGS if data.get(reading) is not None}
        if "battery" in said:
            said["battery"] = m.whole(said["battery"]) * 100 // _FULL_BATTERY
        old = state.attributes
        changed = {reading: new for reading, new in said.items() if new != old.get(reading)}
        if changed:
            self._states[state.device.id] = replace(state, attributes=old | changed, last_activity=str(self._ctx.api.local_now()))
        return tuple(m.Status(state.device, reading, old.get(reading), new, Source.YOLINK) for reading, new in changed.items())

    def snapshot(self) -> tuple[m.DeviceState, ...]:
        return tuple(self._states.values())


def report(ctx: m.AppContext, device_id: str, data: dict[str, em.Value]) -> None:
    message: dict[str, object] = {"data": data}
    ctx.api.receive_mqtt(f"yl-home/orc/{device_id}/report", json.dumps(message).encode())


def _run(ctx: m.AppContext, on_connection: Callable[[bool], None], stop: threading.Event) -> None:
    secrets, timeout = ctx.config.secrets, ctx.config.settings.http_timeout
    device_ids = [leak.value for leak in ctx.config.devices.Leak]
    while not stop.is_set():
        try:
            access_token, expires_in = authenticate(secrets, timeout)
        except Exception:
            _log.exception("yolink: auth failed; retrying in 60s")
            stop.wait(60)
            continue
        try:
            for device_id, data in fetch_leak_states(access_token, device_ids, timeout).items():
                report(ctx, device_id, data["state"] | {"online": data.get("online")})
        except Exception:
            _log.exception("yolink: hydrate failed; continuing without initial state")
        try:
            session = connect(access_token, ctx, on_connection, timeout)
        except Exception:
            _log.exception("yolink: connect failed; retrying in 60s")
            stop.wait(60)
            continue
        stop.wait(max(60, expires_in - 300))
        session.close()


def authenticate(secrets: m.Secrets, timeout: int) -> tuple[str, int]:
    response = requests.post(
        _AUTH_URL,
        data={
            "grant_type": "client_credentials",
            "client_id": secrets.other["YOLINK_ID"],
            "client_secret": secrets.other["YOLINK_SECRET"],
        },
        timeout=timeout,
    )
    response.raise_for_status()
    token: _Token = response.json()
    return token["access_token"], int(token.get("expires_in", 7200))


def fetch_leak_states(access_token: str, device_ids: Sequence[str], timeout: int) -> dict[str, Reading]:
    listed = cast("_Devices", _api_post(access_token, {"method": "Home.getDeviceList"}, timeout))
    tokens = {device["deviceId"]: device["token"] for device in listed["devices"]}
    states: dict[str, Reading] = {}
    for device_id in device_ids:
        device_token = tokens.get(device_id)
        if device_token is None:
            continue
        try:
            body = {"method": "LeakSensor.getState", "targetDevice": device_id, "token": device_token}
            states[device_id] = cast("Reading", _api_post(access_token, body, timeout))
        except Exception:
            _log.exception("yolink: getState failed for %s", device_id)
    return states


def connect(access_token: str, ctx: m.AppContext, on_connection: Callable[[bool], None], timeout: int) -> _PahoSession:
    home_id = cast("_Home", _api_post(access_token, {"method": "Home.getGeneralInfo"}, timeout))["id"]
    disconnect_times: list[float] = []

    def _on_connect(client: mqtt.Client, userdata: object, flags: mqtt.ConnectFlags, rc: ReasonCode, *args: object) -> None:
        if rc != 0:
            _log.warning("yolink: mqtt connect rc=%s", rc)
            return
        client.subscribe(f"yl-home/{home_id}/+/report", qos=0)
        on_connection(True)

    def _on_disconnect(client: mqtt.Client, userdata: object, *args: object) -> None:
        now = time.time()
        disconnect_times[:] = [t for t in disconnect_times if t >= now - _FLAP_WINDOW_SEC] + [now]
        if len(disconnect_times) >= _FLAP_THRESHOLD:
            on_connection(False)

    def _on_message(client: mqtt.Client, userdata: object, msg: mqtt.MQTTMessage) -> None:
        ctx.api.receive_mqtt(msg.topic, msg.payload)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=str(uuid.uuid4()))
    client.username_pw_set(access_token, "")
    client.on_connect = _on_connect
    client.on_disconnect = _on_disconnect
    client.on_message = _on_message
    client.connect(_MQTT_HOST, _MQTT_PORT, keepalive=60)
    client.loop_start()
    return _PahoSession(client)


class _PahoSession:
    def __init__(self, client: mqtt.Client) -> None:
        self._client = client

    def close(self) -> None:
        self._client.loop_stop()
        self._client.disconnect()


def _api_post(access_token: str, body: dict[str, str], timeout: int) -> object:
    response = requests.post(
        _API_URL,
        json=body,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=timeout,
    )
    response.raise_for_status()
    reply: _Reply = response.json()
    return reply["data"]
