from dataclasses import replace
from functools import partial

from orc_engine import model as em

from orc import model as m
from orc.kernel.declarations import Declaration
from orc.log import ActiveTrigger, Message


def declare(config: object) -> Declaration:
    return Declaration(setup=[setup])


def setup(ctx: m.AppContext) -> None:
    mapping: dict[tuple[em.Value, em.Value, str], str] = {(r.device.value, r.button, r.event): r.action for r in ctx.config.remotes}
    ctx.api.add_listener(partial(_on_event, ctx, mapping))


def _on_event(ctx: m.AppContext, mapping: dict[tuple[em.Value, em.Value, str], str], status: m.Status) -> None:
    trigger = ActiveTrigger.get()
    device, attribute, new = status.device, status.attribute, status.new
    action = mapping.get((device.id, new, attribute))
    if action is not None:
        ctx.scheduler.now(
            _run_button, (action, m.Button(device.id, id=trigger.id, log_source=m.LogSource.EXTERNAL)), name="Button", queue=m.Queue.ADHOC
        )


def _run_button(payload: tuple[str, m.Button], *, ctx: m.AppContext) -> None:
    action, trigger = payload
    ActiveTrigger.set(trigger)
    if not ctx.api.run_action(action):
        msg = m.Text(Message.BUTTON_ACTION_UNKNOWN, id=action)
        system = replace(trigger, log_source=m.LogSource.SYSTEM)
        ActiveTrigger.set(system)
        ctx.log.write(msg, notification=m.Notification(("button",)))
        ctx.api.alert(m.Alarm.ATTENTION, text=msg)
