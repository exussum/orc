from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from typing import Any

from orc_engine import model as em

import orc_extras.react
from orc import model as m
from orc.collections import partition
from orc.log import ActiveTrigger
from orc_extras.react.model import AcSubject, CastSubject, Device, FormulaSubject, Log, MqttDeviceSubject, State, Transition

JOB_ID = "react"


def sleep(ctx: m.AppContext, name: str) -> datetime:
    state = ctx.plugin_state[orc_extras.react]
    until = ctx.api.local_now() + state.groups[name].pause
    state.disabled[name] = until
    for watch in state.watches:
        if watch in state.groups[name].watches:
            ctx.scheduler.cancel(_job(watch), m.Queue.ADHOC)
            state.delayed.pop(watch, None)
    ctx.log.write(f"`{name}` sleeping until {until:%H:%M}")
    return until


def wake(ctx: m.AppContext, name: str) -> None:
    ctx.plugin_state[orc_extras.react].disabled.pop(name, None)
    ctx.log.write(f"`{name}` awake")


def disabled_until(state: State, name: str, now: datetime) -> datetime | None:
    until = state.disabled.get(name)
    if until and until > now:
        return until
    state.disabled.pop(name, None)
    return None


def delayed_until(state: State, name: str, now: datetime) -> datetime | None:
    ends = [state.delayed[w] for w in state.groups[name].watches if w in state.delayed]
    until = max(ends, default=None)
    return until if until and until > now else None


def cooling_until(state: State, name: str, now: datetime) -> datetime | None:
    ends = [state.fired[w] + max(w.cooldown, w.delay) for w in state.groups[name].watches if w in state.fired]
    until = max(ends, default=None)
    return until if until and until > now else None


def is_disabled(state: State, watch: em.Watch[Any], now: datetime) -> bool:
    name = state.name_of.get(watch)
    return bool(name and disabled_until(state, name, now))


def _trigger_label(watch: em.Watch[Any], state: State) -> Any:
    if isinstance(watch.condition, Transition):
        return watch.condition.to
    return state.name_of.get(watch, "")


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
    _react(ctx, sources, status, ctx.plugin_state[orc_extras.react].watches)


def _react(ctx: m.AppContext, sources: dict[str, m.DeviceEnum], status: m.Status, watches: list[em.Watch[m.Devices]]) -> None:
    device, attribute, old, new = status.device, status.attribute, status.old, status.new
    source = sources.get(device.id)
    if source is None:
        return
    changes = (em.Change(MqttDeviceSubject(source, attribute), old, new), em.Change(Device(source), old, new))
    state = ctx.plugin_state[orc_extras.react]
    now = ctx.api.local_now()

    awake, paused = partition(watches, lambda e: is_disabled(state, e, now))

    fired: list[em.Watch[m.Devices]] = []
    for outcome in ctx.engine.evaluate(awake, read=_reader(ctx), changes=changes, force=True):
        match outcome:
            case em.Cancel(watch):
                state.delayed.pop(watch, None)
                ctx.scheduler.cancel(_job(watch), m.Queue.ADHOC)
            case em.Defer(watch, when):
                state.fired[watch] = now
                state.delayed[watch] = when
                ctx.scheduler.once(_run_react, when, (outcome, device), id=_job(watch), name=state.name_of[watch])
            case em.Report(em.Watch() as watch, commands) if commands:
                state.fired[watch] = now
                fired.append(watch)

    for watch in paused:
        name = state.name_of[watch]
        ctx.scheduler.once(_recheck, state.disabled[name], (ctx, sources, status, watch), id=f"{JOB_ID}-recheck-{name}", name=name)

    if fired:
        _log(ctx, fired[0], device)
        for watch in fired[1:]:
            ctx.log.write(_line(ctx, watch, device))
        ctx.api.dispatch(ctx.api.squish(map(_command, fired), log_conflicts=True))


def _recheck(ctx: m.AppContext, sources: dict[str, m.DeviceEnum], status: m.Status, watch: em.Watch[m.Devices]) -> None:
    current = _reader(ctx)(MqttDeviceSubject(sources[status.device.id], status.attribute))
    _react(ctx, sources, replace(status, new=current), [watch])


def _job(watch: em.Watch[Any]) -> str:
    return f"{JOB_ID}-{hash(watch)}"


_LIGHT_ON, _LIGHT_OFF, _SOUND_PLAY, _SOUND_PAUSE, _AC_COOL = "💡", "🌑", "🔊", "🔇", "❄️"
_AC_MODES: dict[str, str] = {m.AcMode.COOL: _AC_COOL, m.AcMode.FAN_ONLY: "🌬️", m.AcMode.ECON: "🌿", m.AcMode.DRY: "💧"}


def _emoji(kind: str, value: Any) -> tuple[str, bool] | None:
    """The emoji label for one device's command, and whether the line counts those devices; None keeps the text form."""
    match kind, value:
        case _, bool():
            return None
        case "Light", m.OFF | 0 | m.LightState(switch=m.OFF):
            return _LIGHT_OFF, True
        case "Light", m.ON | int() | m.LightState():
            return _LIGHT_ON, True
        case "Chromecast", m.RESUME | m.YouTubeId():
            return _SOUND_PLAY, True
        case "Chromecast", m.PAUSE | m.STOP:
            return _SOUND_PAUSE, True
        case "AC", m.OFF | m.AcState(power=m.OFF):
            return m.OFF, False
        case "AC", m.AcState(mode=mode, fan_mode=fan, temperature=temperature):
            settings = [str(s) for s in (fan, None if temperature is None else round(temperature)) if s is not None]
            if mode is None:
                settings.insert(0, m.ON)
            return " ".join((_AC_MODES.get(mode or "", _AC_COOL), *settings)), False
    return None


def _summary(command: m.DeviceCommand) -> str:
    counts: dict[tuple[str, bool], int] = {}
    others: list[m.DeviceEnum] = []
    for target in command.subject.all():
        if (found := _emoji(target.kind, command.value)) is None:
            others.append(target)
        else:
            counts[found] = counts.get(found, 0) + 1
    parts = [f"{label} {count}" if counted else label for (label, counted), count in counts.items()]
    if others:
        parts.append(f"set {_targets(others)} {command.value}")
    return " · ".join(parts)


def _targets(what: Iterable[m.DeviceEnum]) -> str:
    return ", ".join(f"`{d.label or d.name}`" for d in what)


def _dispatch(ctx: m.AppContext, watch: em.Watch[m.Devices], device: m.Device) -> None:
    _log(ctx, watch, device)
    ctx.api.dispatch((_command(watch),))


def _log(ctx: m.AppContext, watch: em.Watch[m.Devices], device: m.Device) -> None:
    ActiveTrigger.update(log_source=Log.REACT)
    ctx.log.write(_line(ctx, watch, device))


def _line(ctx: m.AppContext, watch: em.Watch[m.Devices], device: m.Device) -> str:
    state = ctx.plugin_state[orc_extras.react]
    return f"`{device.name}` {_trigger_label(watch, state)} → {_summary(watch.rule.steps[0].command)}"


def _command(watch: em.Watch[m.Devices]) -> m.DeviceCommand:
    command = watch.rule.steps[0].command
    return em.Command(command.subject, command.value, tag=em.Always())


def _run_react(payload: tuple[em.Defer[m.Devices], m.Device], *, ctx: m.AppContext) -> None:
    deferred, device = payload
    ctx.plugin_state[orc_extras.react].delayed.pop(deferred.watch, None)
    match ctx.engine.evaluate((deferred,), read=_reader(ctx), force=True):
        case (em.Report(em.Watch() as watch, commands),) if commands:
            ctx.plugin_state[orc_extras.react].fired[watch] = ctx.api.local_now()
            _dispatch(ctx, watch, device)
