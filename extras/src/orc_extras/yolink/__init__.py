"""YoLink leak-sensor integration.

Registers the ``Leak`` device type, a status capture, and a boot-time MQTT client.
Runtime state (api, config, device enums) comes only through the AppContext captured
at setup(); module tops import orc leaf modules for types and helpers.
"""

from functools import partial
from typing import Any, NamedTuple

from orc_engine import cast

import orc_extras.yolink
from orc import model as m
from orc.kernel.declarations import Declaration
from orc.log import ActiveTrigger
from orc.model import AppContext
from orc_extras.yolink import plugins
from orc_extras.yolink.dal import yosmart
from orc_extras.yolink.dal.interfaces import CloudBackend

_SIGNAL_WEAK_THRESHOLD = -90


class Services(NamedTuple):
    cloud: CloudBackend = yosmart


class Msg:
    CONNECTED = "YoLink {name!c} connected"
    DISCONNECTED = "YoLink {name!c} disconnected"
    WATER_DETECTED = "Water detected in {name!c}"
    WATER_CLEARED = "Water cleared in {name!c}"
    LOW_BATTERY = "Low battery on {name!c} ({battery})"
    BATTERY_RESTORED = "Battery restored on {name!c} ({battery})"
    WEAK_SIGNAL = "Weak signal on {name!c} ({signal} dBm)"
    SIGNAL_RESTORED = "Signal restored on {name!c} ({signal} dBm)"
    INTERVAL_CHANGED = "Report interval for {name!c} changed to {interval}s"
    OFFLINE = "{name!c} offline"
    ONLINE = "{name!c} online"


def setup(ctx: AppContext) -> None:
    backend = ctx.config.services_for(Services).cloud
    ctx.plugin_state[orc_extras.yolink] = plugins.states_for(ctx.config.devices.Leak)
    ctx.api.add_state_provider("YoLink Sensor", partial(leak_state, ctx))
    plugins.start(ctx, backend, partial(_on_transition, ctx))


def test_sensor(ctx: AppContext, device: str) -> None:
    plugins.simulate_transition(ctx, device, partial(_on_transition, ctx))


def leak_state(ctx: AppContext) -> list[m.DeviceStatus]:
    """Per-sensor state rows for core's generic state renderer.

    Each row carries ``action`` so core renders the name as a clickable runner that
    hits ``/api/run/Test Leak Sensor?device=<name>`` — the config-declared plugin.
    """
    return [
        m.DeviceStatus(
            name=s.name,
            label=s.name,
            action="Test Leak Sensor",
            details={
                "state": s.state,
                "connected": s.connected,
                "online": s.online,
                "battery": s.battery.value if s.battery is not None else None,
                "signal": s.signal,
                "interval": s.interval,
                "last_change": s.last_change,
            },
        )
        for s in plugins.snapshot(ctx)
    ]


def declare(config: Any) -> Declaration:
    return Declaration(
        services=Services,
        setup=[setup],
        button_labels={"Test Leak Sensor": "Test {device}"},
        secrets={"YOLINK_ID": str, "YOLINK_SECRET": str},
    )


def _on_transition(ctx: AppContext, name: str, kind: plugins.TransitionKind, old: Any, new: Any) -> None:
    api = ctx.api
    msg = None
    notification: m.Notification | None = m.Notification(("yolink", name))
    match kind:
        case "connection":
            msg = m.Text(Msg.CONNECTED if new == "connected" else Msg.DISCONNECTED, name=name)
            if cast.instance(ctx.plugin_state[orc_extras.yolink], plugins.State).first:
                notification = None
        case "leak" if new in (plugins.STATE_WET, plugins.STATE_DRY):
            msg = m.Text(Msg.WATER_DETECTED if new == plugins.STATE_WET else Msg.WATER_CLEARED, name=name)
            notification = m.Notification(("leak", name))
        case "battery":
            old_critical = old is not None and old.is_critical
            if new.is_critical and not old_critical:
                msg = m.Text(Msg.LOW_BATTERY, name=name, battery=new.value)
            elif old_critical and not new.is_critical:
                msg = m.Text(Msg.BATTERY_RESTORED, name=name, battery=new.value)
        case "signal":
            old_weak = old is not None and old <= _SIGNAL_WEAK_THRESHOLD
            new_weak = new <= _SIGNAL_WEAK_THRESHOLD
            if new_weak and not old_weak:
                msg = m.Text(Msg.WEAK_SIGNAL, name=name, signal=new)
            elif old_weak and not new_weak:
                msg = m.Text(Msg.SIGNAL_RESTORED, name=name, signal=new)
        case "interval" if old is not None:
            msg = m.Text(Msg.INTERVAL_CHANGED, name=name, interval=new)
        case "online" if old is not None:
            msg = m.Text(Msg.ONLINE if new else Msg.OFFLINE, name=name)

    if msg:
        ActiveTrigger.update(log_source=m.LogSource.PLUGIN)
        ctx.log.write(msg, notification=notification)
        wet = kind == "leak" and new == plugins.STATE_WET
        api.alert(m.Alarm.EMERGENCY if wet else m.Alarm.ATTENTION, text=msg)
