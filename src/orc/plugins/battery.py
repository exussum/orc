from functools import partial
from typing import Any

from orc import model as m
from orc.log import ActiveTrigger, Message


def declare(declarations: Any) -> None:
    declarations.declare(setup=[setup])


def setup(ctx: m.AppContext) -> None:
    ctx.api.add_listener(partial(_on_event, ctx))


def _on_event(ctx: m.AppContext, status: m.Status) -> None:
    device, attribute, old, new = status.device, status.attribute, status.old, status.new
    if attribute != "battery":
        return
    level = m.BatteryLevel.from_fraction(new, 100)
    was_critical = old is not None and m.BatteryLevel.from_fraction(old, 100).is_critical
    if level.is_critical and not was_critical:
        ctx.scheduler.now(_log_low, (device.name, level.value), name="Low battery")


def _log_low(payload: tuple[str, str], *, ctx: m.AppContext) -> None:
    name, level = payload
    ActiveTrigger.set(m.Trigger("battery", log_source=m.LogSource.SYSTEM))
    msg = m.Text(Message.LOW_BATTERY, device=name, level=level)
    ctx.log.write(msg, notification=m.Notification(("battery", name), "/device/"))
