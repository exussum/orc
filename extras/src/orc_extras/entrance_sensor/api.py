from datetime import timedelta
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from orc_engine import cast
from orc_engine import model as em

import orc_extras.entrance_sensor
from orc import model as m
from orc.log import ActiveThread, ActiveTrigger
from orc.plugins import state_of

SNAPSHOT_NAME = "entrance_sensor"
CLEANUP_JOB_ID = "trigger-sensor"
TRIGGER_MSG = "Entrance sensor triggered"
APPLYING = "Applying {name!c} rules"


class Log(m.LogSourceEnum):
    ENTRANCE = "entrance"


class Visit(NamedTuple):
    thread: UUID
    present_before: frozenset[str]


class State(NamedTuple):
    visit: Visit | None = None


def _on_event(ctx: m.AppContext, sensor: SimpleNamespace, status: m.Status) -> None:
    if _entrance_motion_changed(sensor, status):
        visit = state_of(ctx, orc_extras.entrance_sensor, State).visit or Visit(uuid7(), frozenset(ctx.api.present_names()))
        ActiveTrigger.update(log_source=Log.ENTRANCE)
        ActiveThread.set(visit.thread)
        if not state_of(ctx, orc_extras.entrance_sensor, State).visit:
            ctx.plugin_state[orc_extras.entrance_sensor] = State(visit)
            ctx.log.write(m.Text(TRIGGER_MSG))
        # Not run here: this is the mqtt thread, and the lights wouldn't be sent until every other command was done.
        ctx.scheduler.now(_run_motion, (sensor, status.new), name="Entrance Motion")


def _entrance_motion_changed(sensor: SimpleNamespace, status: m.Status) -> bool:
    return (
        status.attribute == "motion"
        and status.old != status.new
        and status.device.id == sensor.setting.entrance.value
        and status.new in (sensor.setting.active_event, sensor.setting.inactive_event)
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
    visit = state_of(ctx, orc_extras.entrance_sensor, State).visit
    ctx.plugin_state[orc_extras.entrance_sensor] = State()
    present = ctx.api.check_presence(probe=True)
    ctx.api.resume_presence()
    ctx.scheduler.release_queue(m.Queue.IOT)
    people = present - {payload.setting.listener}
    door_open = not people and _door_open(ctx, payload)

    if people or door_open:
        ctx.api.run_action(payload.rules.present)
        ctx.log.write(m.Text.literal(payload.message.log_door_open if door_open else payload.message.log_present))
    elif payload.setting.listener in present:
        ctx.api.restore_scene(SNAPSHOT_NAME, ())
        ctx.api.run_action(payload.rules.absent)
        ctx.log.write(m.Text.literal(payload.message.log_absent))
    else:
        # A remote scene ends when everyone leaves; its snapshot would hold back the next arrival's lights.
        ctx.engine.pop_snapshot(m.ORC_SYSTEM_SNAPSHOT)
        end = ctx.api.local_now() + timedelta(minutes=payload.setting.snapshot)
        ctx.api.override_scene(SNAPSHOT_NAME, ctx.config.ad_hoc_routines[payload.rules.shutdown].commands, end, SNAPSHOT_NAME)
        ctx.log.write(m.Text.literal(payload.message.log_shutdown))
        if not cast.instance(visit, Visit).present_before and not present:
            ctx.log.write(m.Text.literal(payload.message.log_nobody), notification=m.Notification(("entrance",), "/presence/"))


def _door_open(ctx: m.AppContext, sensor: SimpleNamespace) -> bool:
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
