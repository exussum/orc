import socket
from dataclasses import asdict
from typing import Any

from flask import Blueprint, request
from orc_engine import cast
from orc_engine import model as em

import orc_extras.lg_ac as lg_ac
from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.lg_ac import api
from orc_extras.lg_ac.dal import capture
from orc_extras.lg_ac.dal.mqtt.thinq import SOURCE
from orc_extras.lg_ac.model import LogSource, State

lg_ac_bp = Blueprint("lg_ac", __name__)


@lg_ac_bp.get("/route")
def route(*, ctx: m.AppContext) -> dict[str, Any] | list[Any]:
    s = _state(ctx).settings
    mqtt_ip = socket.gethostbyname(s.fqdn)  # the device connects to the broker by IP
    return api.route(s.hostname, s.https_advertise, mqtt_ip, s.mqtts_advertise)


@lg_ac_bp.get("/route/certificate")
def route_certificate(*, ctx: m.AppContext) -> dict[str, Any] | list[Any]:
    if request.args.get("name"):
        return api.cert_response(api.ca().cert_pem)
    return {"resultCode": "0000", "result": ["common-server", "aws-iot"]}


@lg_ac_bp.post("/device/<device_id>/certificate")
def device_certificate(device_id: str, *, ctx: m.AppContext) -> dict[str, Any] | list[Any]:
    body = request.get_json(force=True)
    signed = api.sign_device_csr(body["csr"].encode(), device_id)
    ActiveTrigger.set(m.Broker(name=device_id, origin=SOURCE, log_source=LogSource.LG_AC))
    ctx.log.write(m.Text("AC {id}: paired", id=device_id[:8]))
    return api.cert_response(signed)


@lg_ac_bp.get("/devices")
def devices(*, ctx: m.AppContext) -> dict[str, Any] | list[Any]:
    return list(_units(ctx))


@lg_ac_bp.get("/capture")
def capture_dump(*, ctx: m.AppContext) -> dict[str, Any] | list[Any]:
    return capture.dump(_state(ctx).frames)


@lg_ac_bp.get("/state")
def state(*, ctx: m.AppContext) -> dict[str, Any] | list[Any]:
    units = _units(ctx)
    device_id: str | None = request.args.get("device") or next(reversed(units), None)
    if device_id is None:
        return {"error": "no device"}
    return asdict(units.get(device_id, m.AcState()))


@lg_ac_bp.post("/command")
def command(*, ctx: m.AppContext) -> dict[str, Any] | list[Any]:
    units = _units(ctx)
    body = dict(request.get_json(force=True))
    device_id: str | None = body.pop("device", None) or next(reversed(units), None)
    unit = next((d for d in ctx.config.devices.AC if str(d.value) == device_id), None)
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
    ctx.log.write(m.Text("AC {id}: {asked}", id=device_id[:8], asked=asked))
    ctx.api.dispatch((em.Command(m.Devices(unit), asked),), force=True)
    return {"status": "sent", "device": device_id, "command": str(asked)}


def _state(ctx: m.AppContext) -> State:
    return cast.instance(ctx.plugin_state[lg_ac], State)


def _units(ctx: m.AppContext) -> dict[str, m.AcState]:
    # in the order they first reported, so the last one is the default
    return {state.device.id: m.AcState(**state.attributes) for state in ctx.api.device_states() if state.device.source == SOURCE}
