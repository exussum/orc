import socket
from typing import TYPE_CHECKING, TypedDict, cast

from flask import Blueprint, current_app, request
from orc_engine import model as em

import orc_extras.lg_ac as lg_ac
from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.lg_ac import api
from orc_extras.lg_ac.dal.mqtt.thinq import SOURCE
from orc_extras.lg_ac.model import LogSource

if TYPE_CHECKING:
    from orc.interfaces.web import OrcFlask

lg_ac_bp = Blueprint("lg_ac", __name__)
app = cast("OrcFlask", current_app)


class _SigningRequest(TypedDict):
    csr: str


class _Command(TypedDict, total=False):
    device: str
    mode: str
    fan_mode: str
    temperature: float


@lg_ac_bp.get("/route")
def route() -> dict[str, object] | list[object]:
    s = cast("lg_ac.State", app.orc.plugin_memory[lg_ac]).settings
    mqtt_ip = socket.gethostbyname(s.fqdn)  # the device connects to the broker by IP
    return api.route(s.hostname, s.https_advertise, mqtt_ip, s.mqtts_advertise)


@lg_ac_bp.get("/route/certificate")
def route_certificate() -> dict[str, object] | list[object]:
    if request.args.get("name"):
        return api.cert_response(api.ca().cert_pem)
    return {"resultCode": "0000", "result": ["common-server", "aws-iot"]}


@lg_ac_bp.post("/device/<device_id>/certificate")
def device_certificate(device_id: str) -> dict[str, object] | list[object]:
    body: _SigningRequest = request.get_json(force=True)
    signed = api.sign_device_csr(body["csr"].encode(), device_id)
    ActiveTrigger.set(m.Broker(name=device_id, origin=SOURCE, log_source=LogSource.LG_AC))
    app.orc.log.write(m.Text("AC {id}: paired", id=device_id[:8]))
    return api.cert_response(signed)


@lg_ac_bp.get("/devices")
def devices() -> dict[str, object] | list[object]:
    return list(_units())


@lg_ac_bp.get("/capture")
def capture_dump() -> dict[str, object] | list[object]:
    return list(cast("lg_ac.State", app.orc.plugin_memory[lg_ac]).frames)


@lg_ac_bp.get("/state")
def state() -> dict[str, object] | list[object]:
    units = _units()
    device_id: str | None = request.args.get("device") or next(reversed(units), None)
    if device_id is None:
        return {"error": "no device"}
    return {**units.get(device_id, m.AcState()).attributes()}


@lg_ac_bp.post("/command")
def command() -> dict[str, object] | list[object]:
    units = _units()
    body: _Command = request.get_json(force=True)
    device_id = body.get("device") or next(reversed(units), None)
    unit = next((d for d in app.orc.config.devices.AC if str(d.value) == device_id), None)
    if device_id is None or unit is None:
        return {"error": "no device"}
    current = units.get(device_id, m.AcState())
    if body.get("mode") == "off":
        asked = m.AcState(power=m.OFF)
    else:
        asked = m.AcState(
            m.ON,
            body.get("mode") or current.mode or "cool",
            body.get("fan_mode") or current.fan_mode,
            body.get("temperature") or current.temperature,
        )
        if asked.fan_mode is None or asked.temperature is None:
            return {"error": "a setpoint needs fan_mode and temperature"}
    app.orc.log.write(m.Text("AC {id}: {asked}", id=device_id[:8], asked=asked))
    app.orc.api.dispatch((em.Command(m.Devices(unit), asked),), force=True)
    return {"status": "sent", "device": device_id, "command": str(asked)}


def _units() -> dict[str, m.AcState]:
    # in the order they first reported, so the last one is the default
    return {
        state.device.id: m.AcState.from_attributes(state.attributes)
        for state in app.orc.api.device_states()
        if state.device.source == SOURCE
    }
