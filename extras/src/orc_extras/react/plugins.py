from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from orc_engine import model as em

import orc_extras.react
from orc import model as m
from orc.collections import partition
from orc.log import ActiveTrigger
from orc_extras.react.model import AcSubject, CastSubject, Device, FormulaSubject, Log, MqttDeviceSubject, Rules

RUNNING = "Running {name!c}"
SLEEPING = "{name!c} sleeping until {until:%H:%M}"
AWAKE = "{name!c} awake"

JOB_ID = "react"


def sleep(ctx: m.AppContext, name: str) -> datetime:
    rules, state = ctx.plugin_config[orc_extras.react], ctx.plugin_state[orc_extras.react]
    until = ctx.api.local_now() + rules.groups[name].pause
    state["disabled"][name] = until
    for watch in rules.watches:
        if watch in rules.groups[name].watches:
            ctx.scheduler.cancel(_job(watch), m.Queue.ADHOC)
            state["delayed"].pop(_job(watch), None)
    ctx.log.write(m.Text(SLEEPING, name=name, until=until))
    return until


def wake(ctx: m.AppContext, name: str) -> None:
    ctx.plugin_state[orc_extras.react]["disabled"].pop(name, None)
    ctx.log.write(m.Text(AWAKE, name=name))


def disabled_until(disabled: Mapping[str, datetime], name: str, now: datetime) -> datetime | None:
    until = disabled.get(name)
    return until if until and until > now else None


def delayed_until(rules: Rules, delayed: Mapping[str, datetime], name: str, now: datetime) -> datetime | None:
    ends = [delayed[job] for job in map(_job, rules.groups[name].watches) if job in delayed]
    until = max(ends, default=None)
    return until if until and until > now else None


def cooling_until(ctx: m.AppContext, rules: Rules, name: str) -> datetime | None:
    return max(filter(None, (ctx.engine.cooling_until(w) for w in rules.groups[name].watches)), default=None)


def is_disabled(rules: Rules, disabled: Mapping[str, datetime], watch: em.Watch[Any], now: datetime) -> bool:
    name = rules.name_of.get(watch)
    return bool(name and disabled_until(disabled, name, now))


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
    _react(ctx, sources, status, ctx.plugin_config[orc_extras.react].watches)


def _react(ctx: m.AppContext, sources: dict[str, m.DeviceEnum], status: m.Status, watches: list[em.Watch[m.Devices]]) -> None:
    device, attribute, old, new = status.device, status.attribute, status.old, status.new
    source = sources.get(device.id)
    if source is None:
        return
    changes = (em.Change(MqttDeviceSubject(source, attribute), old, new), em.Change(Device(source), old, new))
    rules, state = ctx.plugin_config[orc_extras.react], ctx.plugin_state[orc_extras.react]
    disabled = dict(state["disabled"].items())  # one query, however many watches there are
    now = ctx.api.local_now()

    awake, paused = partition(watches, lambda e: is_disabled(rules, disabled, e, now))

    fired: list[em.Watch[m.Devices]] = []
    for outcome in ctx.engine.evaluate(awake, read=_reader(ctx), changes=changes):
        match outcome:
            case em.Cancel(watch):
                state["delayed"].pop(_job(watch), None)
                ctx.scheduler.cancel(_job(watch), m.Queue.ADHOC)
            case em.Defer(watch, when):
                state["delayed"][_job(watch)] = when
                ctx.scheduler.once(_run_react, when, outcome, id=_job(watch), name=rules.name_of[watch])
            case em.Report(em.Watch() as watch, commands) if commands:
                fired.append(watch)

    for watch in paused:
        name = rules.name_of[watch]
        ctx.scheduler.once(_recheck, disabled[name], (sources, status, watch), id=f"{JOB_ID}-recheck-{name}", name=name)

    if fired:
        _log(ctx, fired[0])
        for watch in fired[1:]:
            ctx.log.write(_line(ctx, watch))
        ctx.api.dispatch(ctx.api.squish(map(_command, fired), log_conflicts=True))


def _recheck(payload: tuple[dict[str, m.DeviceEnum], m.Status, em.Watch[m.Devices]], *, ctx: m.AppContext) -> None:
    sources, status, watch = payload
    current = _reader(ctx)(MqttDeviceSubject(sources[status.device.id], status.attribute))
    _react(ctx, sources, replace(status, new=current), [watch])


def _job(watch: em.Watch[Any]) -> str:
    return f"{JOB_ID}-{hash(watch)}"


def _dispatch(ctx: m.AppContext, watch: em.Watch[m.Devices]) -> None:
    _log(ctx, watch)
    ctx.api.dispatch((_command(watch),))


def _log(ctx: m.AppContext, watch: em.Watch[m.Devices]) -> None:
    ActiveTrigger.update(log_source=Log.REACT)
    ctx.log.write(_line(ctx, watch))


def _line(ctx: m.AppContext, watch: em.Watch[m.Devices]) -> m.Text:
    return m.Text(RUNNING, name=ctx.plugin_config[orc_extras.react].name_of[watch])


def _command(watch: em.Watch[m.Devices]) -> m.DeviceCommand:
    command = watch.rule.steps[0].command
    return em.Command(command.subject, command.value, tag=em.Always())


def _run_react(payload: em.Defer[m.Devices], *, ctx: m.AppContext) -> None:
    ctx.plugin_state[orc_extras.react]["delayed"].pop(_job(payload.watch), None)
    match ctx.engine.evaluate((payload,), read=_reader(ctx)):
        case (em.Report(em.Watch() as watch, commands),) if commands:
            _dispatch(ctx, watch)
