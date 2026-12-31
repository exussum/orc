from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from itertools import starmap
from typing import Any

from orc_engine import model as em

import orc_extras.react
from orc import model as m
from orc.collections import partition
from orc.log import ActiveTrigger
from orc.plugins import state_of
from orc_extras.react.model import AcSubject, CastSubject, Delay, Device, FormulaSubject, Log, MqttDeviceSubject, Sleep, State

RUNNING = "Running {name!c}"
SLEEPING = "{name!c} sleeping until {until:%H:%M}"
AWAKE = "{name!c} awake"

JOB_ID = "react"


def sleep(ctx: m.AppContext, name: str) -> datetime:
    rule = state_of(ctx, orc_extras.react, State).rule(name)
    until = ctx.api.local_now() + rule.pause
    with ctx.plugin_state as states:
        state = state_of(ctx, orc_extras.react, State)
        naps = dict(state.sleeping) | {name: until}
        states[orc_extras.react] = state._replace(sleeping=tuple(starmap(Sleep, naps.items())))
    for watch in rule.watches:
        ctx.scheduler.cancel(_job(watch), m.Queue.ADHOC)
        _forget_delay(ctx, watch)
    ctx.log.write(m.Text(SLEEPING, name=name, until=until))
    return until


def wake(ctx: m.AppContext, name: str) -> None:
    with ctx.plugin_state as states:
        state = state_of(ctx, orc_extras.react, State)
        states[orc_extras.react] = state._replace(sleeping=tuple(nap for nap in state.sleeping if nap.name != name))
    ctx.log.write(m.Text(AWAKE, name=name))


def sleeping(ctx: m.AppContext) -> dict[str, datetime]:
    now = ctx.api.local_now()
    return {nap.name: nap.until for nap in state_of(ctx, orc_extras.react, State).sleeping if nap.until > now}


def delayed_until(state: State, name: str, now: datetime) -> datetime | None:
    watches = state.rule(name).watches
    ends = [delay.until for delay in state.delayed if delay.watch in watches]
    until = max(ends, default=None)
    return until if until and until > now else None


def cooling_until(ctx: m.AppContext, name: str) -> datetime | None:
    return max(filter(None, (ctx.engine.cooling_until(w) for w in state_of(ctx, orc_extras.react, State).rule(name).watches)), default=None)


def _reader(ctx: m.AppContext) -> em.Read:
    world_read = ctx.api.reader()

    def read(subject: em.Subject) -> em.Value:
        match subject:
            case MqttDeviceSubject(device, attribute):
                found = ctx.api.device_state(str(device.value))
                return found.attributes.get(attribute) if found else None
            case AcSubject(device):
                status = next((s for s in ctx.api.capture_acs() if s.what is device), None)
                return status.state if status else None
            case CastSubject(device):
                sound = next((s for s in ctx.api.sound_states() if s.what is device), None)
                return sound.playback.value if sound else None
            case FormulaSubject(function, args):
                return function(ctx, *args)
            case _:
                return world_read(subject)

    return read


def _on_event(ctx: m.AppContext, sources: dict[str, m.DeviceEnum], status: m.Status) -> None:
    if status.device.id in sources:
        ctx.scheduler.now(_run_event, (sources, status), name="React")


def _run_event(payload: tuple[dict[str, m.DeviceEnum], m.Status], *, ctx: m.AppContext) -> None:
    sources, status = payload
    _react(ctx, sources, status, state_of(ctx, orc_extras.react, State).watches)


def _react(ctx: m.AppContext, sources: dict[str, m.DeviceEnum], status: m.Status, watches: Iterable[em.Watch[m.Devices]]) -> None:
    device, attribute, old, new = status.device, status.attribute, status.old, status.new
    source = sources.get(device.id)
    if source is None:
        return
    changes = (em.Change(MqttDeviceSubject(source, attribute), old, new), em.Change(Device(source), old, new))
    state = state_of(ctx, orc_extras.react, State)
    asleep = sleeping(ctx)

    awake, paused = partition(watches, lambda watch: state.name_of(watch) in asleep)

    fired: list[em.Watch[m.Devices]] = []
    for outcome in ctx.engine.evaluate(awake, read=_reader(ctx), changes=changes):
        match outcome:
            case em.Cancel(watch):
                _forget_delay(ctx, watch)
                ctx.scheduler.cancel(_job(watch), m.Queue.ADHOC)
            case em.Defer(watch, when):
                _delay(ctx, watch, when)
                ctx.scheduler.once(_run_react, when, outcome, id=_job(watch), name=state.name_of(watch))
            case em.Report(em.Watch() as watch, commands) if commands:
                fired.append(watch)

    for watch in paused:
        name = state.name_of(watch)
        ctx.scheduler.once(_recheck, asleep[name], (sources, status, watch), id=f"{JOB_ID}-recheck-{name}", name=name)

    if fired:
        _log(ctx, fired[0])
        for watch in fired[1:]:
            ctx.log.write(_line(ctx, watch))
        ctx.api.dispatch(ctx.api.squish(map(_command, fired), log_conflicts=True))


def _recheck(payload: tuple[dict[str, m.DeviceEnum], m.Status, em.Watch[m.Devices]], *, ctx: m.AppContext) -> None:
    sources, status, watch = payload
    current = _reader(ctx)(MqttDeviceSubject(sources[status.device.id], status.attribute))
    _react(ctx, sources, replace(status, new=current), [watch])


def _delay(ctx: m.AppContext, watch: em.Watch[Any], when: datetime) -> None:
    with ctx.plugin_state as states:
        state = state_of(ctx, orc_extras.react, State)
        delays = dict(state.delayed) | {watch: when}
        states[orc_extras.react] = state._replace(delayed=tuple(starmap(Delay, delays.items())))


def _forget_delay(ctx: m.AppContext, watch: em.Watch[Any]) -> None:
    with ctx.plugin_state as states:
        state = state_of(ctx, orc_extras.react, State)
        states[orc_extras.react] = state._replace(delayed=tuple(delay for delay in state.delayed if delay.watch != watch))


def _job(watch: em.Watch[Any]) -> str:
    return f"{JOB_ID}-{hash(watch)}"


def _dispatch(ctx: m.AppContext, watch: em.Watch[m.Devices]) -> None:
    _log(ctx, watch)
    ctx.api.dispatch((_command(watch),))


def _log(ctx: m.AppContext, watch: em.Watch[m.Devices]) -> None:
    ActiveTrigger.update(log_source=Log.REACT)
    ctx.log.write(_line(ctx, watch))


def _line(ctx: m.AppContext, watch: em.Watch[m.Devices]) -> m.Text:
    return m.Text(RUNNING, name=state_of(ctx, orc_extras.react, State).name_of(watch))


def _command(watch: em.Watch[m.Devices]) -> m.DeviceCommand:
    command = watch.rule.steps[0].command
    return em.Command(command.subject, command.value, tag=em.Always())


def _run_react(payload: em.Defer[m.Devices], *, ctx: m.AppContext) -> None:
    _forget_delay(ctx, payload.watch)
    match ctx.engine.evaluate((payload,), read=_reader(ctx)):
        case (em.Report(em.Watch() as watch, commands),) if commands:
            _dispatch(ctx, watch)
