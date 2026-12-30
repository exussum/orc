from datetime import timedelta
from typing import NamedTuple

from orc_engine import cast

import orc_extras.yolink
from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.yolink.dal.yosmart import Source

STATE_DRY = "normal"
STATE_WET = "alert"


class State(NamedTuple):
    connected: bool | None = None  # unknown until the first login


class Msg:
    CONNECTED = "YoLink connected"
    DISCONNECTED = "YoLink disconnected"
    WATER_DETECTED = "Water detected in {name!c}"
    WATER_CLEARED = "Water cleared in {name!c}"
    BATTERY_RESTORED = "Battery restored on {name!c} ({level})"
    OFFLINE = "{name!c} offline"
    ONLINE = "{name!c} online"


def test_alarm(ctx: m.AppContext, device: str) -> None:
    if any(leak.device.name == device for leak in _leaks(ctx)):
        _announce_water(ctx, device, wet=True)
        ctx.scheduler.once(_end_test, ctx.api.local_now() + timedelta(seconds=5), device, name=f"YoLink test revert {device}")


def leak_state(ctx: m.AppContext) -> list[m.DeviceStatus]:
    connected = _state(ctx).connected
    return [
        m.DeviceStatus(
            name=leak.device.name,
            label=leak.device.name,
            action="Test Leak Alarm",
            details={
                "state": leak.attributes.get("state"),
                "connected": bool(connected),
                "online": leak.attributes.get("online"),
                "battery": leak.attributes.get("battery"),
                "interval": leak.attributes.get("interval"),
                "last_change": leak.last_activity,
            },
        )
        for leak in _leaks(ctx)
    ]


def _on_event(ctx: m.AppContext, status: m.Status) -> None:
    if status.device.source != Source.YOLINK:
        return
    name, old, new = status.device.name, status.old, status.new
    match status.attribute:
        case "state" if new == STATE_WET or (old, new) == (STATE_WET, STATE_DRY):
            _announce_water(ctx, name, wet=new == STATE_WET)
        case "battery" if old == 0:
            text = m.Text(Msg.BATTERY_RESTORED, name=name, level=m.BatteryLevel.from_fraction(new, 100).value)
            _announce(ctx, text, m.Notification(("battery", name), "/device/"))
        case "online" if old is not None:
            _announce(ctx, m.Text(Msg.ONLINE if new else Msg.OFFLINE, name=name))


def _state(ctx: m.AppContext) -> State:
    return cast.instance(ctx.plugin_state[orc_extras.yolink], State)


def _on_connection(ctx: m.AppContext, connected: bool) -> None:
    before = _state(ctx).connected
    ctx.plugin_state[orc_extras.yolink] = State(connected)
    if connected != before:
        ActiveTrigger.set(m.Broker("YoLink", origin=Source.YOLINK, log_source=m.LogSource.PLUGIN))
        push = m.Notification((Source.YOLINK, "YoLink")) if before is not None else None
        _announce(ctx, m.Text(Msg.CONNECTED if connected else Msg.DISCONNECTED), push, m.Alarm.ATTENTION)


def _end_test(payload: str, *, ctx: m.AppContext) -> None:
    if not any(leak.device.name == payload and leak.attributes.get("state") == STATE_WET for leak in _leaks(ctx)):
        _announce_water(ctx, payload, wet=False)


def _leaks(ctx: m.AppContext) -> list[m.DeviceState]:
    return [state for state in ctx.api.device_states() if state.device.source == Source.YOLINK]


def _announce_water(ctx: m.AppContext, name: str, wet: bool) -> None:
    text = m.Text(Msg.WATER_DETECTED if wet else Msg.WATER_CLEARED, name=name)
    _announce(ctx, text, m.Notification(("leak", name)), m.Alarm.EMERGENCY if wet else m.Alarm.ATTENTION)


def _announce(ctx: m.AppContext, text: m.Text, notification: m.Notification | None = None, severity: m.Alarm | None = None) -> None:
    with ActiveTrigger.scoped(log_source=m.LogSource.PLUGIN):
        ctx.log.write(text, notification=notification)
        if severity is not None:
            ctx.api.alert(severity, text=text)
