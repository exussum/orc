from typing import Any

from orc_engine import cast

import orc_extras.lg_ac
from orc.model import AppContext, DeviceStatus
from orc_extras.lg_ac.dal import capture
from orc_extras.lg_ac.dal.mqtt.interfaces import Transport
from orc_extras.lg_ac.model import State


def record_frame(ctx: AppContext, topic: str, doc: dict[str, Any]) -> None:
    with ctx.plugin_state as states:
        state = cast.instance(states[orc_extras.lg_ac], State)
        states[orc_extras.lg_ac] = state._replace(frames=capture.record(state.frames, topic, doc))


def ac_status(transport: Transport, ctx: AppContext) -> list[DeviceStatus]:
    rows = []
    connected = transport.devices()
    for device in ctx.config.devices.AC:
        device_id = str(device.value)
        state = transport.fetch_state(device_id)
        rows.append(
            DeviceStatus(
                name=device.name,
                label=device.label,
                details={
                    "connected": device_id in connected,
                    "power": state.power,
                    "mode": state.mode,
                    "fan": state.fan_mode,
                    "target": state.temperature,
                    "current": state.current_temperature,
                },
            )
        )
    return rows
