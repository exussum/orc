import contextlib
import hashlib
import logging
import math
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor as Pool
from dataclasses import replace
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from functools import partial
from importlib import resources  # nosemgrep: python37-compatibility-importlib2
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, TypedDict, assert_never, cast

from orc_engine import cast as engine_cast
from orc_engine import engine
from orc_engine import model as em
from orc_queue import AnyJob, Job, aware
from skyfield import almanac
from skyfield.api import load, load_file, wgs84
from yarl import URL

from orc import alerts, config, plugins
from orc import model as m
from orc.collections import of_type
from orc.dal import broker, net, push, sqlite
from orc.dal.sqlite import durations as _durations
from orc.dal.sqlite import init_db as init_db
from orc.dal.sqlite import load_durations as load_durations
from orc.dal.sqlite import update_avg as update_avg
from orc.decorators import cached, cached_last
from orc.kernel.declarations import Declaration
from orc.log import ActiveThread, ActiveTrigger, LogContext, Message

if TYPE_CHECKING:
    from skyfield.almanac import _Twilight
    from skyfield.api import _Timescale

    from orc.dal.interfaces import Adapter

DEFAULT_ALERT_PATH = str((Path(__file__).parent / "static" / "alert.wav").resolve())
ORC_SYSTEM_SNAPSHOT = m.ORC_SYSTEM_SNAPSHOT

_log = logging.getLogger(__name__)

_STATE_SORT_STOP = -2
_STATE_SORT_INT = -1
_STATE_SORT_ON = 0
_STATE_SORT_OTHER = 1

_ctx: m.AppContext | None = None
_retry_stats: tuple[m.RetryStats, ...] = ()

last_seen = net.presence.seen


type _Job = tuple[m.Dispatch, m.DeviceEnum, m.DeviceCommand]


class Timing(TypedDict):
    avg: float
    samples: int
    delay: str


class RoutineTiming(Timing):
    name: str | None


class Actions(TypedDict):
    rooms: dict[str, Timing]
    routines: dict[str, RoutineTiming]
    plugins: dict[str, Timing]
    people: list[str]


def set_ctx(ctx: m.AppContext) -> None:
    global _ctx
    _ctx = ctx


def context() -> m.AppContext:
    assert _ctx is not None
    return _ctx


def duration_stats() -> dict[str, tuple[int, float]]:
    return _durations()


def fetch_durations() -> dict[str, int]:
    return {name: math.ceil(avg) for name, (_, avg) in duration_stats().items()}


def actions() -> Actions:
    delays, stats = action_delays(), duration_stats()

    def timing(name: str) -> Timing:
        samples, avg = stats.get(name, (0, 0.0))
        return {"avg": round(avg, 3), "samples": samples, "delay": str(delays.get(name, timedelta()))}

    routines = {id: routine.name for id, routine in config.ad_hoc_routines.items()}
    routines |= {id: rule.name for id, rule in config.schedule_routines.items()}
    return {
        "rooms": {name: timing(name) for name in sorted(config.rooms)},
        "routines": {id: {"name": name, **timing(id)} for id, name in sorted(routines.items())},
        "plugins": {p.name: timing(p.name) for p in of_type(config.plugins, m.CallablePlugin)},
        "people": sorted(person.name for person in config.people),
    }


def action_delays() -> dict[str, timedelta]:
    ad_hoc = {id: routine.delay for id, routine in config.ad_hoc_routines.items()}
    plugins = {p.name: p.delay for p in of_type(config.plugins, m.CallablePlugin)}
    return ad_hoc | plugins


def set_job_paused(id: str, disable: bool, queue: m.QueueName) -> bool:
    return context().scheduler.pause_job(id, disable, queue)


def run_job_now(id: str, queue: m.QueueName, trigger: m.Trigger) -> bool:
    return context().scheduler.run_now(id, queue, trigger)


def cancel_job(id: str, queue: m.QueueName) -> bool:
    return context().scheduler.cancel(id, queue)


def fetch_jobs(queue: m.QueueName, where: Callable[[object], bool] | None = None) -> list[AnyJob[object]]:
    return [job for job in context().scheduler.jobs(queue) if where is None or where(job.payload)]


def local_now() -> datetime:
    return datetime.now(tz=config.settings.tz)


def sync_media() -> None:
    media = Path(config.settings.media_dir)
    files = {p.name for p in media.iterdir()} if media.is_dir() else set()
    rows = sqlite.fetch_media_names()
    for name in files - rows:
        (media / name).unlink()
    sqlite.delete_media(rows - files)


def push_public_key() -> str:
    return config.providers.push.public_key()


def subscribe_push(subscription: m.PushSubscription, *, greet: bool = False) -> None:
    sqlite.insert_push_subscription(subscription)
    if greet:
        notify(
            m.Text(Message.PUSH_GREETING),
            m.Notification(("greeting",)),
            (subscription,),
        )


def unsubscribe_push(endpoint: str) -> None:
    sqlite.delete_push_subscription(endpoint)


def notify(
    action: m.Text,
    notification: m.Notification,
    subscriptions: tuple[m.PushSubscription, ...] | None = None,
) -> None:
    _schedule_push(ActiveTrigger.get().log_source, action.plain(), notification, subscriptions)


def add_listener(fn: m.Listener) -> None:
    broker.add_status_listener(fn)


def register_adapter(adapter: Adapter) -> None:
    config.providers.broker.register(adapter)


def receive_mqtt(topic: str, payload: bytes) -> None:
    broker.receive(topic, payload)


def device_states() -> list[m.DeviceState]:
    return broker.snapshot()


def device_state(target: str) -> m.DeviceState | None:
    return next((s for s in device_states() if str(s.device.id) == target or s.device.name == target), None)


def capture_lights() -> m.Commands:
    found = {state.device.id: state.attributes for state in broker.snapshot()}

    def state(light: m.DeviceEnum) -> int | str:
        match found.get(light.value):
            case {"switch": m.ON, "level": int() | float() | str() as level}:
                return int(level)
            case {"switch": str() as switch}:
                return switch
        return m.OFF

    return tuple(em.Command(m.Devices(light), state(light)) for light in config.devices.Light)


def _fetch_sound(w: m.DeviceEnum) -> m.SoundState:
    match w:
        case config.devices.Chromecast():
            return config.providers.chromecast.fetch_state(w)
        case config.devices.USB():
            return config.providers.audio.fetch_state(w)
        case _:
            raise ValueError(f"{w.name}: no sound provider for {w.kind} devices")


def sound_states() -> tuple[m.SoundState, ...]:
    def read(w: m.DeviceEnum) -> m.SoundState | None:
        try:
            return _fetch_sound(w)
        except Exception:
            _log.warning("could not read the state of %s", w.name, exc_info=True)
            return None

    devices: tuple[m.DeviceEnum, ...] = (*config.devices.Chromecast, *config.devices.USB)
    if not devices:
        return ()
    with Pool(max_workers=len(devices)) as ex:
        return tuple(sound for sound in ex.map(read, devices) if sound is not None)


def capture_sounds() -> m.Commands:
    def restore(sound: m.SoundState) -> tuple[int | str, ...]:
        return (sound.volume, m.RESUME) if sound.playback == m.Playback.PLAYING else (sound.volume,)

    casts = [s for s in sound_states() if s.what.kind == "Chromecast" and (s.volume or s.content)]
    return tuple(em.Command(m.Devices(s.what), value) for s in casts for value in restore(s))


def lights_on() -> int:
    on = {state.device.id for state in broker.snapshot() if state.attributes.get("switch", m.OFF) != m.OFF}
    return sum(light.value in on for light in config.devices.Light)


def sounds_playing() -> int:
    return sum(sound.playback != m.Playback.STOPPED for sound in sound_states())


def capture_acs() -> tuple[m.AcStatus, ...]:
    return tuple(m.AcStatus(w, ac_state(w)) for w in config.devices.AC)


class _AcFields(TypedDict, total=False):
    power: str
    mode: str
    fan_mode: str
    current_temperature: float
    temperature: float


def _given(state: m.AcState) -> _AcFields:
    known = cast("dict[str, object]", vars(state))
    return cast("_AcFields", {name: value for name, value in known.items() if value is not None})


def ac_command(device: m.DeviceEnum, asked: m.AcState) -> m.AcState:
    whole = replace(ac_state(device) or m.AcState(), **_given(asked))
    return replace(whole, mode="cool") if whole.power == m.ON and whole.mode is None else whole


def ac_state(device: m.DeviceEnum) -> m.AcState | None:
    found = device_state(str(device.value))
    if found is None or found.attributes.get("power") is None:
        return None
    return m.AcState.from_attributes(found.attributes)


def capture_sensors() -> list[m.DeviceStatus]:
    found = {s.device.id: s for s in device_states()}
    return [
        m.DeviceStatus(
            name=state.device.name if (state := found.get(sensor.value)) else sensor.label or sensor.name,
            details={**state.attributes, "last_activity": state.last_activity} if state else {},
        )
        for sensor in config.devices.Sensor
    ]


def dewpoint(temp_f: float, humidity: float) -> float:
    temp_c = (temp_f - 32) * 5 / 9
    gamma = math.log(humidity / 100.0) + (17.62 * temp_c) / (243.12 + temp_c)
    dewpoint_c = (243.12 * gamma) / (17.62 - gamma)
    return dewpoint_c * 9 / 5 + 32


def add_state_provider(title: str, provider: m.StateProvider) -> None:
    config.registry.state_providers[title] = provider


def declare_core() -> Declaration:
    return Declaration(
        controllable=["Light", "Chromecast", "AC", "USB"],
        dispatch={
            "Light": _dispatch_light,
            "Chromecast": _dispatch_chromecast,
            "USB": _dispatch_usb,
            "AC": _dispatch_ac,
            "Presence": _dispatch_presence,
        },
    )


def run_action(
    id: str,
    *,
    device: str | None = None,
    skip_delay: bool = False,
) -> bool:
    trigger = ActiveTrigger.get()
    ctx = context()
    if id == ORC_SYSTEM_SNAPSHOT:
        action = _RunAction(lambda: restore_scene(ORC_SYSTEM_SNAPSHOT, config.default_config.commands), Message.SNAPSHOT_RESTORE)
    elif (plugin := config.plugin(id)) is not None:
        action = _RunAction(lambda: plugins.execute_plugin(ctx, plugin, device), plugin.name, plugin.delay)
    elif id in config.schedule_routines:
        rule = config.schedule_routines[id]
        action = _RunAction(lambda: _run_rule(rule, {person.name for person in config.people}, force=True), rule.name)
    elif id in config.ad_hoc_routines:
        routine = config.ad_hoc_routines[id]
        name = routine.name or id
        active = ctx.engine.snapshot_active(ORC_SYSTEM_SNAPSHOT)
        if isinstance(trigger, m.Button) and routine.snapshot and not active:
            end = local_now() + routine.snapshot
            commands = _pause_not_stop(routine.commands)
            action = _RunAction(lambda: override_scene(ORC_SYSTEM_SNAPSHOT, commands, end, name), name)
        else:
            base = config.reset_config.commands if routine.reset else ()
            commands = (*base, *routine.commands)
            if routine.snapshot and active:
                commands = _pause_not_stop(commands)
            action = _RunAction(lambda: dispatch(commands, force=True), name, routine.delay)
    else:
        return False

    display = m.Text(Message.RUNNING, name=action.name)
    with _record_duration(id):
        if action.delay and not skip_delay:
            when = local_now() + action.delay

            def run(payload: None, *, ctx: m.AppContext) -> None:
                line = ctx.log.write(display)
                if id != ORC_SYSTEM_SNAPSHOT:
                    ctx.log.last_action = line.text
                action.fn()

            with ActiveThread.open():
                ctx.log.write(m.Text(Message.TASK_QUEUED, id=action.name, when=when))
                ctx.scheduler.once(run, when, id=id, name=action.name, queue=m.Queue.ADHOC)
        else:
            with ActiveThread.open():
                line = ctx.log.write(display)
                if id != ORC_SYSTEM_SNAPSHOT:
                    ctx.log.last_action = line.text
                action.fn()
    return True


def run_room(id: str, state: str | None) -> None:
    room = config.rooms[id]
    match state:
        case m.ON:
            commands = room.commands
        case m.OFF:
            commands = squish(room.commands, state_override=m.OFF)
        case m.FOLLOW:
            others = (c for group in config.rooms.values() for c in group.commands)
            commands = (*squish(others, state_override=m.OFF), *room.commands)
        case _:
            raise ValueError(f"Unknown room state: {state}")
    with ActiveThread.open():
        line = context().log.write(m.Text(Message.ROOM_SET, id=id, state=state))
        context().log.last_action = line.text
        with _record_duration(id):
            dispatch(commands, force=True)


def _pause_not_stop(commands: m.Commands) -> m.Commands:
    return tuple(
        replace(c, value=m.PAUSE) if c.value == m.STOP and all(w.kind == "Chromecast" for w in c.subject.all()) else c for c in commands
    )


def snapshot_counts(commands: m.Commands) -> tuple[int, int]:
    lights = sum(1 for c in commands if c.subject.one().kind == "Light" and c.value != m.OFF)
    sounds = sum(1 for c in commands if c.value == m.RESUME)
    return lights, sounds


def override_scene(key: str, commands: m.Commands, end: datetime, label: str) -> None:
    if not context().engine.snapshot_active(key):
        captured = capture_lights() + capture_sounds()
        context().engine.save_snapshot(key, m.SnapShot(captured, end, label))
        lights, sounds = snapshot_counts(captured)
        context().log.write(m.Text(Message.SNAPSHOT_TAKEN, name=label, end=end, lights=lights, sounds=sounds))
    dispatch(commands, force=True)


def restore_scene(key: str, commands: m.Commands) -> None:
    snapshot = context().engine.pop_snapshot(key)
    if snapshot:
        commands = snapshot.routine
        context().log.write(m.Text(Message.SNAPSHOT_RESTORED, name=snapshot.label))
    dispatch(commands, force=True)


def dispatch(commands: m.Commands, force: bool = False) -> None:
    commands = squish(commands)
    survived = set(commands) if force else set(context().engine.apply_override(commands))
    streams: dict[m.YouTubeId, m.Stream] = {}
    for id in {c.value for c in commands if c in survived and isinstance(c.value, m.YouTubeId)}:
        file = _media(m.MediaKind.YOUTUBE, f"{id}.m4a", partial(config.providers.chromecast.download_youtube, id))
        streams[id] = m.Stream(_media_url(file.name), file.title)

    todo: list[_Job] = []
    for command in commands:
        w = command.subject.one()
        if command not in survived:
            context().log.write(m.Text(Message.RULE_SUPPRESSED, kind=w.kind))
        elif w in config.virtual_devices:
            context().log.write(m.Text(Message.VIRTUAL_DEVICE_SKIPPED, device=w.name), skipped="virtual device")
        elif (dispatch_handler := config.registry.dispatch_handlers.get(w.kind)) is None:
            raise LookupError(f"no dispatch handler for `{w.kind}`")
        else:
            if isinstance(command.value, m.AcState):
                command = replace(command, value=ac_command(w, command.value))
            elif isinstance(command.value, m.YouTubeId):
                command = replace(command, value=streams[command.value])
            todo.append((dispatch_handler, w, command))

    with Pool(max_workers=max(1, len(todo)), initializer=LogContext.active().activate) as ex:
        list(ex.map(_dispatch_one, todo))


def alert(severity: m.Alarm, *, text: m.Text | None = None, path: str | None = None) -> None:
    if (text is None) == (path is None):
        raise ValueError("alert() requires exactly one of text or path")
    device = _alarm_device(severity)
    if path is not None and not isinstance(device, config.devices.USB):
        raise ValueError(f"{device!r}: alert() takes a local file path, which only USB devices can play")

    if severity is m.Alarm.EMERGENCY:
        dispatch(config.routines[config.settings.emergency_routine].commands, force=True)
        if text is not None:
            warning: m.AlertVideo | m.Speak
            try:
                warning = m.AlertVideo(alert_video(text.plain()))
            except Exception as exc:
                context().log.write(m.Text(Message.ALERT_VIDEO_FAILED, exc=exc))
                warning = m.Speak(text.plain())
            dispatch((em.Command(m.Devices(config.devices.Chromecast), warning),), force=True)
            if not isinstance(device, config.devices.Chromecast):
                dispatch((em.Command(m.Devices(device), m.Speak(text.plain())),), force=True)
    elif text is not None:
        dispatch((em.Command(m.Devices(device), m.Speak(text.plain())),), force=True)
    else:
        assert path is not None
        dispatch((em.Command(m.Devices(device), path),), force=True)


def fetch_retry_stats() -> tuple[m.RetryStats, ...]:
    return _retry_stats


def tv_toggle(bl_device: m.DeviceEnum) -> None:
    config.providers.blaster.tv_toggle(bl_device, config.settings.broadlink_codes)


def clear_theme_override() -> None:
    sqlite.delete_theme_override()


def current_theme_override() -> m.ThemeOverride | None:
    row = sqlite.fetch_theme_override()
    if not row:
        return None
    override = m.ThemeOverride(*row)
    return override if override.end >= local_now().date() and override.name in config.themes else None


def active_theme_override(today: date) -> m.ThemeOverride | None:
    cur = current_theme_override()
    return cur if cur and cur.start <= today <= cur.end else None


def calculate_theme(today: date) -> str:
    return _scheduled_theme(today).name


def set_theme_override(name: str, start: date, end: date) -> None:
    sqlite.insert_theme_override(m.ThemeOverride(name, start, end))


def present_names() -> set[str]:
    return net.presence.present(_presence_cutoff())


def mark_present(names: Iterable[str], when: datetime, forced: bool = False) -> None:
    net.presence.mark(names, when)
    _report_presence(forced)


def set_present(names: Iterable[str], forced: bool = False) -> set[str]:
    present = net.presence.set_present(names, local_now(), _presence_cutoff())
    _report_presence(forced)
    return present


def expire_presence(names: list[str], force: bool = False) -> None:
    net.presence.forget(names, before=None if force else local_now())
    _report_presence(force)


def delete_all_presence() -> None:
    expire_presence(list(net.presence.seen()))


def pause_presence() -> None:
    net.presence.pause(local_now())
    context().scheduler.pause_queue(m.Queue.PRESENCE)


def resume_presence() -> None:
    net.presence.resume()
    _report_presence()
    context().scheduler.release_queue(m.Queue.PRESENCE)


def schedule_presence_check() -> None:
    if config.people:
        context().scheduler.now(_check_presence_job, name="Presence Boot Check", queue=m.Queue.PRESENCE)


def schedule_tag_key_refresh() -> None:
    if config.tags:
        context().scheduler.now(_refresh_tag_keys_job, name="Find Hub Boot Check", queue=m.Queue.PRESENCE)


def refresh_tag_keys() -> None:
    provider = config.providers.findhub
    assert provider is not None
    known = {row.person: row.key for row in sqlite.fetch_tags()}
    for tag in config.tags:
        try:
            key = provider.identity_key(tag.name)
            stored = known.get(tag.person)
            if not stored or stored.eik != key.eik:
                sqlite.upsert_tag_key(tag.person, key)
                net.presence.set_key(tag.person, key)
                context().log.write(m.Text(Message.TAG_KEY_UPDATED, name=tag.person, key=_key_summary(key)))
        except Exception as exc:
            context().log.write(m.Text(Message.TAG_KEY_FAILED, name=tag.person, exc=exc))


def apply_theme_change(name: str, start: date | None, end: date | None) -> None:
    if not name:
        context().log.write(m.Text(Message.THEME_OVERRIDE_CLEARED))
        clear_theme_override()
    else:
        assert start is not None and end is not None
        set_theme_override(name, start, end)
        context().log.write(m.Text(Message.THEME_OVERRIDE_SET, name=name, start=start, end=end))
    rebuild_iot_schedule()


def check_presence(probe: bool = False) -> set[str]:
    present = present_names()
    tagged = net.presence.tagged
    if not config.people and not tagged:
        return present
    stale = set(net.presence.seen()) - present
    net.presence.probe(tagged - present if probe else stale & tagged)
    _report_presence()
    return _scan_lan()


def rescan_presence() -> set[str]:
    stale = [name for name in net.presence.seen() if name not in net.presence.tagged]
    net.presence.forget(stale, before=local_now())
    _report_presence(forced=True)
    return _scan_lan(forced=True)


def get_schedule() -> list[tuple[datetime, m.ThemeEntry]]:
    result: list[tuple[datetime, m.ThemeEntry]] = []
    for x in range(2):
        now = local_now() + timedelta(days=x)
        today = now.date()

        local_midnight = datetime(today.year, today.month, today.day, tzinfo=config.settings.tz)
        sunrise, sunset = _sun_times(local_midnight, config.settings.lat, config.settings.long, config.settings.sunset_lead_hours)

        for entry in _scheduled_theme(today).entries:
            result.append((_entry_time(entry.when, sunrise, sunset, now), entry))
    return result


def squish(
    commands: Iterable[m.DeviceCommand],
    *,
    log_conflicts: bool = False,
    state_override: em.Value = None,
) -> m.Commands:
    grouped: defaultdict[m.DeviceEnum, list[m.DeviceCommand]] = defaultdict(list)
    for command in commands:
        value = command.value if state_override is None else state_override
        for e in command.subject.all():
            grouped[e].append(em.Command(m.Devices(e), value, command.tag))

    flattened: list[m.DeviceCommand] = []
    for what, items in grouped.items():
        squished = _squish(items)
        if log_conflicts and {c.value for c in items} - {c.value for c in squished}:
            states = ", ".join(str(c.value) for c in items)
            context().log.write(m.Text(Message.CONFLICTING_ARMS, device=what.name, states=states))
        flattened.extend(squished)

    flattened.sort(key=_op_cmp)
    return tuple(flattened)


def has_presence(rule: m.Routine) -> bool:
    return bool(_presence(rule).steps)


def is_absent(rule: m.Routine, present_names: set[str]) -> bool:
    presence = _presence(rule)
    return bool(presence.steps) and not presence.holds(context().engine.world(reader(present_names)))


def weather_active(rule: m.Routine, now: datetime) -> bool:
    return rule.where(lambda command: isinstance(command.tag, m.Weather)).holds(
        context().engine.world(lambda _subject: _fetch_weather(now))
    )


def reader(present: set[str] | None = None, now: datetime | None = None) -> em.Read:
    pnames = present_names() if present is None else present
    when = local_now() if now is None else now

    @cached
    def read(subject: em.Subject) -> em.Value:
        match subject:
            case m.PersonSubject(name):
                return name in pnames
            case m.AnyoneSubject():
                return bool(pnames)
            case m.WeatherSubject():
                return _fetch_weather(when) if pnames else frozenset()
            case m.OutsideTemperatureSubject():
                return config.providers.weather.fetch_temperature(when, config.settings.lat, config.settings.long)
            case _:
                raise KeyError(subject)

    return read


def runtime() -> engine.Runtime[m.Devices]:
    return engine.Runtime(config.settings.tz, override_key=ORC_SYSTEM_SNAPSHOT, same=m.fuzzy_eq)


def rebuild_iot_schedule() -> None:
    ctx = context()
    now = local_now()
    jobs: list[Job[object]] = [
        Job(
            aware(run_at),
            None,
            run_schedule_routine,
            m.IotJob(entry.routine, entry.routine_id),
            id=f"iot-{entry.routine_id}-{run_at:%Y-%m-%dT%H:%M}",
            name=entry.routine.name,
            meta=LogContext(m.Trigger(entry.routine_id, log_source=m.LogSource.ROUTINE), None),
        )
        for run_at, entry in get_schedule()
        if now <= run_at
    ]
    ctx.scheduler.sync(jobs, m.Queue.IOT)


def _starts(entry: tuple[datetime, m.ThemeEntry]) -> datetime:
    return entry[0]


def replay_day(now: datetime) -> None:
    jobs = sorted(get_schedule(), key=_starts)
    present = present_names()
    matched = [
        c for when, e in jobs if when <= now and m.SKIP_REPLAY_TAG not in e.routine.tags for c in _matching_items(e.routine, now, present)
    ]
    dispatch(tuple(matched), force=True)


class _RunAction(NamedTuple):
    fn: Callable[[], object]
    name: str
    delay: timedelta = timedelta()


@contextlib.contextmanager
def _record_duration(name: str) -> Iterator[None]:
    start = time.perf_counter()
    yield
    update_avg(name, time.perf_counter() - start)


def _dispatch_one(job: _Job) -> None:
    handler, w, command = job
    try:
        handler(context(), w, command)
    except Exception as exc:
        _report_failure(w, exc)


def _report_failure(w: m.DeviceEnum, exc: Exception) -> None:
    msg = m.Text(Message.DISPATCH_FAILED, device=w.name, exc=exc)
    context().log.write(msg)
    notify(msg, m.Notification(("dispatch",)))
    device = _alarm_device(m.Alarm.ATTENTION)
    command = em.Command(m.Devices(device), m.Speak(msg.plain()))
    for _ in range(2):
        with contextlib.suppress(Exception):
            config.registry.dispatch_handlers[device.kind](context(), device, command)
            return


def _op_cmp(k: m.DeviceCommand) -> tuple[float, int]:
    class_sort = type(k.subject.one())._sort
    match k.value:
        case m.STOP:
            sub_sort = _STATE_SORT_STOP
        case int():
            sub_sort = _STATE_SORT_INT
        case m.ON:
            sub_sort = _STATE_SORT_ON
        case _:
            sub_sort = _STATE_SORT_OTHER
    return (class_sort, sub_sort)


def _squish(items: list[m.DeviceCommand]) -> tuple[m.DeviceCommand, ...]:
    last = items[-1]
    is_level = isinstance(last.value, int)
    match = next((c for c in reversed(items[:-1]) if (c.value == m.STOP if is_level else isinstance(c.value, int))), None)
    return (match, last) if match else (last,)


def _base_theme(today: date) -> str:
    if today.weekday() in (5, 6):
        return m.THEME_DAY_OFF
    try:
        holiday = config.providers.holiday.market_holiday(today)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        with ActiveTrigger.scoped(log_source=m.LogSource.SYSTEM):
            context().log.write(m.Text(Message.HOLIDAY_CHECK_FAILED, day=today, exc=exc))
        return m.THEME_WORK_DAY
    return m.THEME_DAY_OFF if holiday else m.THEME_WORK_DAY


def _scheduled_theme(today: date) -> m.Theme:
    if override := active_theme_override(today):
        theme = config.themes.get(override.name)
    else:
        theme = config.themes.get(today.strftime("%A").lower()) or config.themes.get(_base_theme(today))
    assert theme is not None
    return theme


def _entry_time(when: dt_time | str, sunrise: datetime, sunset: datetime, now: datetime) -> datetime:
    if when == m.SUNRISE:
        return sunrise
    elif when == m.SUNSET:
        return sunset
    clock = engine_cast.instance(when, dt_time)
    return now.replace(hour=clock.hour, minute=clock.minute, second=0)


@cached_last(1)
def _almanac(lat: float, long: float) -> tuple[_Timescale, _Twilight]:
    ephemeris = load_file(str(resources.files("orc_data") / "de421.bsp"))
    return load.timescale(), almanac.dark_twilight_day(ephemeris, wgs84.latlon(lat, long))


def _sun_times(midnight: datetime, lat: float, long: float, sunset_lead_hours: int) -> tuple[datetime, datetime]:
    ts, twilight = _almanac(lat, long)
    start, end = ts.from_datetime(midnight), ts.from_datetime(midnight + timedelta(days=1))
    prev, sunrise, sunset = twilight(start).item(), None, None
    times, phases = almanac.find_discrete(start, end, twilight)
    for t, curr in zip(times, map(int, phases), strict=True):
        if (prev, curr) == (3, 4):
            sunrise = t.astimezone(midnight.tzinfo)
        elif (prev, curr) == (4, 3):
            sunset = t.astimezone(midnight.tzinfo) - timedelta(hours=sunset_lead_hours)
        prev = curr
    assert sunrise is not None and sunset is not None
    return sunrise, sunset


def run_schedule_routine(payload: m.IotJob, *, ctx: m.AppContext) -> None:
    with ActiveThread.open():
        line = ctx.log.write(m.Text(Message.RUNNING, name=payload.rule.name))
        ctx.log.last_action = line.text
        _run_rule(payload.rule, present_names())


def _run_rule(rule: m.Routine, pnames: set[str], *, force: bool = False) -> None:
    if not (matched := _matching_items(rule, local_now(), pnames)):
        tags = [step.command.tag for step in rule.steps if isinstance(step.command.tag, m.Present | m.Weather)]
        people = sorted({tag.name for tag in tags if isinstance(tag, m.Present)})
        if not pnames and not people:
            detail = "nobody home"
        else:
            absent = [f"{name} absent" for name in people if name not in pnames]
            weather = sorted({str(tag) for tag in tags if isinstance(tag, m.Weather)})
            detail = ", ".join([*absent, *weather]) or "no conditions met"
        context().log.write(m.Text(Message.RULE_SKIPPED, detail=detail), skipped=detail)
        return
    elif weather_triggers := {str(c.tag) for c in matched if isinstance(c.tag, m.Weather)}:
        context().log.write(m.Text(Message.RULE_WEATHER, triggers=", ".join(sorted(weather_triggers))))
    dispatch(squish(matched, log_conflicts=True), force=force)


def _presence(rule: m.Routine) -> m.Routine:
    return rule.where(lambda command: isinstance(command.tag, m.Present | m.Anyone))


def _commands(outcomes: tuple[em.Outcome[m.Devices], ...]) -> m.Commands:
    match outcomes:
        case (em.Report(_, commands),):
            return commands
        case _:
            return ()


def _matching_items(rule: m.Routine, now: datetime, pnames: set[str]) -> m.Commands:
    return _commands(context().engine.evaluate((rule,), read=reader(pnames, now)))


def _fetch_weather(now: datetime) -> frozenset[m.WeatherCondition]:
    return config.providers.weather.fetch_weather(now, config.settings.lat, config.settings.long)


def _dispatch_light(ctx: m.AppContext, w: m.DeviceEnum, command: m.DeviceCommand) -> None:
    config.providers.broker.command(w, command.value)


def _dispatch_chromecast(ctx: m.AppContext, w: m.DeviceEnum, command: m.DeviceCommand) -> None:
    match command.value:
        case int():
            config.providers.chromecast.set_volume(w, command.value)
        case m.Speak():
            config.providers.chromecast.speak(w, command.value)
        case m.AlertVideo():
            config.providers.chromecast.play(w, command.value, "Alert")
        case m.Stream():
            config.providers.chromecast.play(w, command.value, command.value.name)
        case m.STOP:
            config.providers.chromecast.stop(w)
        case m.PAUSE:
            config.providers.chromecast.pause(w)
        case m.RESUME:
            config.providers.chromecast.resume(w)
        case _:
            raise ValueError(f"Unsupported Chromecast state: {command.value!r}")


def _dispatch_usb(ctx: m.AppContext, w: m.DeviceEnum, command: m.DeviceCommand) -> None:
    match command.value:
        case int():
            config.providers.audio.set_volume(w, command.value)
        case m.Speak():
            config.providers.audio.speak(w, command.value)
        case m.ON | m.OFF | m.STOP | m.PAUSE | m.RESUME:
            raise ValueError(f"USB devices don't support state {command.value!r}")
        case _:
            config.providers.audio.alert(w, engine_cast.instance(command.value, str))


def _dispatch_ac(ctx: m.AppContext, w: m.DeviceEnum, command: m.DeviceCommand) -> None:
    if not isinstance(command.value, m.AcState):
        raise ValueError(f"AC devices don't support state {command.value!r}")
    config.providers.broker.command(w, command.value)


def _dispatch_presence(ctx: m.AppContext, w: m.DeviceEnum, command: m.DeviceCommand) -> None:
    # A Presence device's value is its person name. Minutes stamp the check-in that far ahead, so an entrance delete keeps it,
    # and a timer forces the expire then. A new number replaces the pending timer.
    person = w.value
    match command.value:
        case int(minutes) if minutes > 0 and not isinstance(minutes, bool):
            when = local_now() + timedelta(minutes=minutes)
            mark_present([person], when, forced=True)
            ctx.scheduler.once(_expire_presence_job, when, person, id=f"presence-{person}", name="Presence Expire")
        case _:
            raise ValueError(f"Presence devices only take a number of minutes, got {command.value!r}")


def _expire_presence_job(payload: str, *, ctx: m.AppContext) -> None:
    expire_presence([payload], force=True)


def _schedule_push(title: str, body: str, notification: m.Notification, subscriptions: tuple[m.PushSubscription, ...] | None) -> None:
    context().scheduler.now(_push_job, (title, body, notification, subscriptions), name="Push")


def _push_job(payload: tuple[str, str, m.Notification, tuple[m.PushSubscription, ...] | None], *, ctx: m.AppContext) -> None:
    title, body, notification, subscriptions = payload
    for subscription in subscriptions or sqlite.fetch_push_subscriptions():
        try:
            config.providers.push.send(subscription, title, body, notification)
        except push.Gone:
            sqlite.delete_push_subscription(subscription.endpoint)
        except Exception as exc:
            with ActiveTrigger.scoped(log_source=m.LogSource.SYSTEM):
                context().log.write(m.Text(Message.PUSH_FAILED, endpoint="…" + subscription.endpoint[-8:], exc=exc))


def log_external(status: m.Status) -> None:
    if status.source is m.Source.EXTERNAL:
        context().log.write(
            m.Text(Message.EXTERNAL_CHANGE, device=status.device.name, attribute=status.attribute, old=status.old, new=status.new)
        )


def _alarm_device(severity: m.Alarm) -> m.DeviceEnum:
    device: m.DeviceEnum | None
    match severity:
        case m.Alarm.WARNING:
            device = config.settings.warning_device
        case m.Alarm.ATTENTION:
            device = config.settings.attention_device
        case m.Alarm.EMERGENCY:
            device = config.settings.emergency_device
        case _:
            assert_never(severity)
    assert device is not None
    return device


def _check_presence_job(payload: None, *, ctx: m.AppContext) -> set[str]:
    return check_presence()


def _scan_lan(forced: bool = False) -> set[str]:
    found, errors = net.scan_presence(config.people)
    for name, exc in errors:
        msg = m.Text(Message.PRESENCE_SCAN_FAILED, name=name, exc=exc)
        context().log.write(msg, notification=m.Notification(("presence",), "/presence/"))
        alert(m.Alarm.ATTENTION, text=msg)
    return set_present(found, forced)


def _report_presence(forced: bool = False) -> None:
    detected, lost = net.presence.report(_presence_cutoff(), forced)
    if detected:
        context().log.write(m.Text(Message.PRESENCE_DETECTED, name=", ".join(detected)))
    if lost:
        context().log.write(m.Text(Message.PRESENCE_LOST, name=", ".join(lost)))


def _presence_cutoff() -> datetime:
    return local_now() - timedelta(hours=config.settings.presence_hours)


def _key_summary(key: m.BleKey) -> str:
    paired = datetime.fromtimestamp(key.anchor, tz=config.settings.tz)
    return f"{hashlib.sha256(key.eik).hexdigest()[:8]} paired {paired:%Y-%m-%d %H:%M:%S}"


def _refresh_tag_keys_job(payload: None, *, ctx: m.AppContext) -> None:
    refresh_tag_keys()


def refresh_retry_stats() -> None:
    global _retry_stats
    _retry_stats = config.providers.hub.fetch_retry_stats()


def alert_video(text: str) -> str:
    name = f"alert-{hashlib.sha256(text.encode()).hexdigest()[:16]}.mp4"
    _media(m.MediaKind.ALERT, name, partial(_write_alert_video, text))
    return _media_url(name)


def _write_alert_video(text: str, path: Path) -> str:
    path.write_bytes(alerts.render_alert_video(text))
    return text


def _media(kind: m.MediaKind, name: str, make: Callable[[Path], str]) -> m.MediaFile:
    path = Path(config.settings.media_dir) / name
    if (file := sqlite.fetch_media_file(name)) is None or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        sqlite.delete_media((name,))
        file = m.MediaFile(name, kind, make(path), local_now())
        sqlite.insert_media(file)
    return file


def _media_url(name: str) -> str:
    return str(URL(config.settings.base_url) / "media" / name)
