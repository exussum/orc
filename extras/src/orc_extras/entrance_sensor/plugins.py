from datetime import timedelta
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import UUID, uuid4

from orc_engine import model as em

import orc_extras.entrance_sensor
from orc import model as m
from orc.log import ActiveThread, ActiveTrigger

SNAPSHOT_NAME = "entrance_sensor"
CLEANUP_JOB_ID = "trigger-sensor"
TRIGGER_MSG = "Entrance sensor triggered"
APPLYING = "Applying {name!c} rules"


class Visit(NamedTuple):
    thread: UUID
    present_before: set[str]


class Log(m.LogSourceEnum):
    ENTRANCE = "entrance"


def _on_event(ctx: m.AppContext, sensor: SimpleNamespace, status: m.Status) -> None:
    device, attribute, old, new = status.device, status.attribute, status.old, status.new
    if _entrance_motion_changed(sensor, device, attribute, old, new):
        # The listener runs on the mqtt network thread, where a publish is only
        # queued until the callback returns: dispatching here holds the light
        # command behind the chromecast I/O the same dispatch triggers. Run on
        # the scheduler's coordinator; None grace so a busy coordinator delays, never drops.

        previous = ctx.plugin_state[orc_extras.entrance_sensor]
        if previous:
            thread, present_before = previous.thread, previous.present_before
        else:
            thread, present_before = uuid4(), set(ctx.api.present_names())
        ctx.plugin_state[orc_extras.entrance_sensor] = Visit(thread, present_before)
        ActiveTrigger.update(log_source=Log.ENTRANCE)
        ActiveThread.set(thread)
        if not previous:
            ctx.log.write(m.Text(TRIGGER_MSG))
        ctx.scheduler.now(_run_motion, (sensor, new), name="Entrance Motion")


def _entrance_motion_changed(sensor: SimpleNamespace, device: m.Device, attribute: str, old: Any, new: Any) -> bool:
    return (
        attribute == "motion"
        and old != new
        and device.id == sensor.setting.entrance.value
        and new in (sensor.setting.active_event, sensor.setting.inactive_event)
    )


def _run_motion(payload: tuple[SimpleNamespace, Any], *, ctx: m.AppContext) -> None:
    sensor, new = payload
    if new == sensor.setting.active_event:
        ctx.scheduler.pause_queue(m.Queue.IOT)
        ctx.api.pause_presence()
        ctx.api.delete_all_presence()
        restore = _restorable(ctx, sensor, ctx.engine.pop_snapshot(SNAPSHOT_NAME))
        timed_name, timed_commands = _timed_commands(ctx, sensor)
        ctx.log.write(m.Text(APPLYING, name=timed_name))
        ctx.api.dispatch((*restore, *timed_commands))
    else:
        ctx.api.run_action(sensor.rules.inside)
    ctx.scheduler.once(
        _run_trigger_sensor_off,
        ctx.api.local_now() + timedelta(minutes=sensor.setting.cleanup_delay_minutes),
        sensor,
        id=CLEANUP_JOB_ID,
        name="Entrance Cleanup",
    )


def _run_trigger_sensor_off(payload: SimpleNamespace, *, ctx: m.AppContext) -> None:
    visit = ctx.plugin_state[orc_extras.entrance_sensor]
    ctx.plugin_state[orc_extras.entrance_sensor] = None
    present = ctx.api.check_presence(probe=True)
    ctx.api.resume_presence()
    ctx.scheduler.release_queue(m.Queue.IOT)
    people = present - {payload.setting.listener}
    door_open = not people and _door_open(ctx, payload)

    if people or door_open:
        ctx.api.run_action(payload.rules.present)
        ctx.log.write(m.Text.literal(payload.message.log_door_open if door_open else payload.message.log_present))
    elif payload.setting.listener in present:
        # Visitor left, the listener stayed: restore the pre-visit state
        ctx.api.restore_scene(SNAPSHOT_NAME, ())
        ctx.api.run_action(payload.rules.absent)
        ctx.log.write(m.Text.literal(payload.message.log_absent))
    else:
        # A remote scene ends when everyone leaves; its snapshot would hold back the next arrival's lights.
        ctx.engine.pop_snapshot(m.ORC_SYSTEM_SNAPSHOT)
        end = ctx.api.local_now() + timedelta(minutes=payload.setting.snapshot)
        ctx.api.override_scene(SNAPSHOT_NAME, ctx.config.ad_hoc_routines[payload.rules.shutdown].commands, end, SNAPSHOT_NAME)
        ctx.log.write(m.Text.literal(payload.message.log_shutdown))
        if not visit.present_before and not present:
            ctx.log.write(m.Text.literal(payload.message.log_nobody), notification=m.Notification(("entrance",), "/presence/"))


def _door_open(ctx: m.AppContext, sensor: SimpleNamespace) -> bool:
    # An open entrance door means someone is around even if presence hasn't seen them.
    # A door never seen over MQTT reads as closed, falling back to the presence-only
    # decision like the old unreachable-hub path.
    device = ctx.api.device_state(sensor.setting.patio_door.value)
    return device is not None and device.attributes.get("contact") == "open"


def _timed_commands(ctx: m.AppContext, sensor: SimpleNamespace) -> tuple[str, m.Commands]:
    for outcome in ctx.engine.evaluate(sensor.timed, read=ctx.api.reader()):
        match outcome:
            case em.Report(em.Rule(name=name), commands) if commands:
                return name, commands
    return "(no window found)", ()


def _restorable(ctx: m.AppContext, sensor: SimpleNamespace, snapshot: m.SnapShot | None) -> m.Commands:
    # The snapshot is captured after the inside rule ran, so its state for those
    # lights is plugin-caused, not household state - don't replay it.
    if snapshot is None:
        return ()
    inside = {d for c in ctx.config.ad_hoc_routines[sensor.rules.inside].commands for d in c.subject.all()}
    return tuple(c for c in snapshot.routine if c.subject.one() not in inside)
