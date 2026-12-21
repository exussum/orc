import json
import string
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import cache
from itertools import chain, groupby
from pathlib import Path
from typing import Any, NamedTuple, cast, override
from urllib.parse import urlparse
from uuid import UUID

import psutil
from flask import Blueprint, Flask, abort, redirect, render_template, request
from flask import current_app as _current_app
from flask.wrappers import Response
from markupsafe import Markup, escape
from orc_engine import model as em
from orc_queue import CronJob, Job
from werkzeug.exceptions import HTTPException
from werkzeug.wrappers import Response as BaseResponse
from yarl import URL

import orc
from orc import api, config
from orc import model as m
from orc.collections import Box, ConcaveCorner, boxes, concave_corners, pack, where
from orc.kernel import cast as kernel_cast
from orc.log import ActiveThread, ActiveTrigger, Message

_DEVICE_TYPE_ORDER = {"Light": 0, "Chromecast": 2, "AC": 3}
_GRID_WIDTH = 5


_STATIC = Path(orc.__file__).parent / "static"
_MANIFEST = json.loads((_STATIC / "manifest.json").read_text())


_LINK_HOSTS = ("meet.google.com", "zoom.us", "teams.microsoft.com")


class OrcFlask(Flask):
    orc: m.AppContext


class PresenceStatus(NamedTuple):
    name: str
    hostnames: list[str]
    last_seen: datetime | None
    present: bool


class HighlightRow(NamedTuple):
    name: str
    start: str
    end: str


class ButtonCell:
    def __init__(self, obj: Any, id: str, duration: float) -> None:
        self.obj, self.id, self.duration = obj, id, duration

    def __getattr__(self, name: str) -> Any:
        try:
            return getattr(self.obj, name)
        except AttributeError:
            return None

    @property
    def no_func(self) -> bool:
        """Nothing to run server-side: a plugin with no --function. Ad hocs carry commands."""
        return self.func is None and self.commands is None


class SceneCell(NamedTuple):
    button: ButtonCell
    column: int
    row: int
    title: str


class DeviceRow(NamedTuple):
    name: str
    id: str
    type: str
    icon: str
    toggle: bool
    level: int
    on: bool
    volume: int
    temperature: int | None
    color: bool
    hue: int | None
    saturation: int | None
    kelvin: int | None


class DeviceGroup(NamedTuple):
    rows: list[DeviceRow]
    locked: bool


class DeviceCard(NamedTuple):
    title: str
    toggles: list[DeviceGroup]
    rows: list[DeviceGroup]


class JobRow(NamedTuple):
    routine_id: str
    name: str
    absent: bool
    weather: bool
    presence: bool
    skip_replay: bool


class QueuedRow(NamedTuple):
    start: str
    until: str


app = cast(OrcFlask, _current_app)

bp = Blueprint("controls", __name__)


@bp.app_template_filter("html")
def html(text: m.Text) -> Markup:
    return Markup(_HTML.format(text.template, **text.values))  # nosemgrep: explicit-unescape-with-markup


@bp.errorhandler(400)
@bp.errorhandler(404)
def http_error(exc: HTTPException) -> tuple[dict[str, str], int]:
    return {"error": exc.description or ""}, exc.code or 500


@bp.after_request
def cache_control(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.app_context_processor
def app_name() -> dict[str, str]:
    return {"app_name": _app_name()}


@bp.app_context_processor
def host_stats() -> dict[str, Any]:
    return {
        "load": psutil.getloadavg(),
        "rss_mib": psutil.Process().memory_info().rss // 2**20,
        "free_mib": psutil.virtual_memory().available // 2**20,
    }


@bp.route("/manifest.json")
def manifest() -> dict[str, Any]:
    title = _app_name()
    return {**_MANIFEST, "name": title, "short_name": title}


@bp.route("/hooks.js")
def hooks() -> Response:
    return Response(_hooks_bundle(tuple(config.registry.scripts.items())), mimetype="text/javascript")


@bp.route("/system/")
def cfg() -> str:
    today = api.local_now().date()
    tomorrow = today + timedelta(days=1)
    ActiveTrigger.set(m.Trigger("theme", log_source=m.LogSource.SYSTEM))
    plugin_htmls = {name.rsplit("/", 1)[-1]: Markup("<pre>{}</pre>").format(text) for name, text in sorted(config.plugin_configs.items())}
    html = Markup("<pre>{}</pre>").format(_config_text(config.config_dir))

    states = [(title, fn()) for title, fn in config.registry.state_providers.items()]
    # One button per device: each actionable state row whose action is a
    # device-section plugin (row.action -> plugin name, row.name -> device).
    device_plugins = {p.name: p for p in config.plugins_in("device")}
    device_buttons = [row for title, rows in states for row in rows if row.action in device_plugins]

    return render_template(
        "system.html",
        html=html,
        plugin_htmls=plugin_htmls,
        plugins=config.plugins_in("system"),
        ad_hoc_routines=where(config.ad_hoc_routines, section="system"),
        snapshots={name: (snap, api.snapshot_counts(snap.routine)) for name, snap in app.orc.engine.snapshots().items()},
        today_theme=api.calculate_theme(today),
        tomorrow_theme=api.calculate_theme(tomorrow),
        theme_override=api.current_theme_override(),
        lights=api.capture_lights(),
        sounds=api.sound_states(),
        sensors=[replace(s, details=_with_dewpoint(s.details)) for s in api.capture_sensors()],
        retry_stats={s.id: s for s in api.fetch_retry_stats()},
        durations=api.fetch_durations(),
        plugin_states=dict(states),
        device_buttons=device_buttons,
        device_plugins=device_plugins,
        registry=config.registry,
        scheduled_queues=_scheduled_queues(app.orc, api.local_now()),
        base_url=config.settings.base_url or request.url_root.rstrip("/"),
    )


@bp.route("/device/")
def device() -> str:
    light_states = {c.subject.one().name: c.value for c in api.capture_lights()}
    light_attributes = {s.device.id: s.attributes for s in api.device_states()}
    sound_states = {s.what.name: s.volume for s in api.sound_states()}
    ac_temperatures = {s.what.name: round(s.state.temperature) for s in api.capture_acs() if s.state and s.state.temperature is not None}
    all_devices = list(chain.from_iterable(cls for name, cls in config.devices.items() if name in config.registry.controllable_devices))

    def make_device(d: Any) -> DeviceRow:
        level = _to_level(light_states.get(d.name))
        capabilities = {c.name for c in d.capabilities}
        attributes = light_attributes.get(d.value, {})
        mode = attributes.get("colorMode")
        return DeviceRow(
            name=d.label,
            id=d.name,
            type=d.kind,
            icon=config.registry.device_icons.get(d.kind, "light-bulb"),
            toggle=d.kind not in ("AC", "Chromecast", "USB") and "change_level" not in capabilities,
            level=level,
            on=level > 0,
            volume=sound_states.get(d.name, 0),
            temperature=ac_temperatures.get(d.name),
            color="color" in capabilities,
            hue=_int_or_none(attributes.get("hue")) if mode == "RGB" else None,
            saturation=_int_or_none(attributes.get("saturation")) if mode == "RGB" else None,
            kelvin=_int_or_none(attributes.get("colorTemperature")) if mode == "CT" else None,
        )

    def sort_key(d: Any) -> tuple[int, bool, str]:
        has_level = "change_level" in {c.name for c in d.capabilities}
        return (_DEVICE_TYPE_ORDER.get(d.kind, 99), has_level, d.name)

    def by_name(rows: Iterable[DeviceRow]) -> list[DeviceGroup]:
        groups: dict[str, list[DeviceRow]] = {}
        for row in rows:
            groups.setdefault(row.name, []).append(row)
        return [DeviceGroup(group, len(group) > 1 and len({row._replace(id="") for row in group}) == 1) for group in groups.values()]

    cards = []
    for room in sorted({d.room for d in all_devices}):
        devices = [make_device(d) for d in sorted((d for d in all_devices if d.room == room), key=sort_key)]
        for kind in ([d for d in devices if d.type != "AC"], [d for d in devices if d.type == "AC"]):
            if kind:
                cards.append(DeviceCard(room, by_name(d for d in kind if d.toggle), by_name(d for d in kind if not d.toggle)))
    return render_template("device.html", cards=cards)


@bp.route("/api/run/<id>")
def run_routine(id: str) -> dict[str, Any]:
    skip_delay = request.args.get("skip_delay") == "1"
    ActiveTrigger.set(m.Trigger(id, log_source=m.LogSource.MANUAL))
    if not api.run_action(id, device=request.args.get("device"), skip_delay=skip_delay):
        abort(404, "Unknown routine")
    queued = _queued_runs().get(id)
    return {"queued": queued._asdict() if queued else None}


@bp.route("/api/presence/<name>/checkin")
def checkin_presence(name: str) -> dict[str, Any]:
    ActiveTrigger.set(m.Trigger(_person(name), log_source=m.LogSource.MANUAL))
    with ActiveThread.open():
        app.orc.log.write(m.Text(Message.PRESENCE_CHECKED_IN, name=name))
        api.mark_present([name], api.local_now() + timedelta(hours=config.settings.checkin_hours), forced=True)
    return {}


@bp.route("/api/presence/<name>/expire")
def expire_presence(name: str) -> dict[str, Any]:
    ActiveTrigger.set(m.Trigger(_person(name), log_source=m.LogSource.MANUAL))
    with ActiveThread.open():
        app.orc.log.write(m.Text(Message.PRESENCE_EXPIRED, name=name))
        api.expire_presence([name], force=True)
    return {}


@bp.route("/")
def index() -> str:
    durations = api.fetch_durations()
    cells, page_boxes, page_concave_corners = _scene_layout(durations)

    return render_template(
        "scene.html",
        highlight_configs=[
            HighlightRow(b.id, b.stripe_from.strftime("%H:%M"), b.stripe_to.strftime("%H:%M")) for b in config.buttons if b.stripe_from
        ],
        cells=cells,
        queued=_queued_runs(),
        boxes=page_boxes,
        concave_corners=page_concave_corners,
        rooms=config.rooms,
        last_run=app.orc.log.last_action,
        present=len(api.present_names()),
        lights_on=api.lights_on(),
        sounds_playing=api.sounds_playing(),
        schedule_routines=config.schedule_routines,
        durations=durations,
    )


def _scene_layout(durations: dict[str, int]) -> tuple[list[SceneCell], list[Box], list[ConcaveCorner]]:
    actions_by_routine_id = where(config.ad_hoc_routines, section="scene") | {p.name: p for p in config.plugins_in("scene")}
    cells_by_routine_id = {id: ButtonCell(action, id, durations.get(id, 0)) for id, action in actions_by_routine_id.items()}

    group_id_by_routine_id = {b.id: b.group for b in config.buttons}
    cells_by_group_id = defaultdict(list)
    for id, cell in cells_by_routine_id.items():
        cells_by_group_id[group_id_by_routine_id.get(id, "")].append(cell)

    titles_by_group_id = {g.id: g.title for g in config.button_groups} | {"": ""}

    placed, page_boxes, page_concave_corners = [], [], []
    for id, shape in pack(_GRID_WIDTH, cells_by_group_id):
        page_boxes += boxes(shape)
        page_concave_corners += concave_corners(shape)
        # row-major through the shape, so config order reads left to right, top to bottom
        for n, (x, y) in enumerate(sorted(shape, key=lambda c: (c[1], c[0]))):
            placed.append(SceneCell(cells_by_group_id[id][n], x, y, titles_by_group_id[id] if n == 0 else ""))
    return placed, page_boxes, page_concave_corners


def _queued_runs() -> dict[str, QueuedRow]:
    delays = api.action_delays()
    return {
        job.id: QueuedRow((job.run_at - delays.get(job.id, timedelta())).isoformat(), job.run_at.isoformat())
        for job in api.fetch_jobs(m.Queue.ADHOC)
        if not job.disable
    }


ROLLUP_WINDOW = timedelta(seconds=5)


class LogRow(NamedTuple):
    head: m.Line
    children: tuple[m.Line, ...]


def group_log(lines: Sequence[m.Line]) -> list[LogRow]:
    """Newest-first lines in, newest-first rows out. Pure: the page's view of the flat log.

    Oldest first: a thread is one row where its oldest line is. A standalone Collapse line joins
    the row before it when that is a standalone Collapse run from the same source within ROLLUP_WINDOW.
    A run's row is headed by a summary line counting it, and its children are all the run's lines.
    """
    groups: list[list[m.Line]] = []
    by_thread: dict[UUID, list[m.Line]] = {}
    for line in reversed(lines):
        run = groups[-1] if groups else []
        if line.thread is not None:
            if line.thread not in by_thread:
                by_thread[line.thread] = []
                groups.append(by_thread[line.thread])
            by_thread[line.thread].append(line)
        elif (
            run
            and run[0].thread is None
            and run[0].source == line.source
            and run[0].collapse
            and line.collapse
            and line.timestamp - run[-1].timestamp <= ROLLUP_WINDOW
        ):
            run.append(line)
        else:
            groups.append([line])
    return [_row(group) for group in reversed(groups)]


def _row(group: list[m.Line]) -> LogRow:
    if group[0].thread is None and len(group) > 1:
        first = group[0]
        summary = m.Line(first.timestamp, m.Text(Message.ROLLED_UP, count=len(group)), first.source, None, frozenset())
        return LogRow(summary, tuple(group))
    return LogRow(group[0], tuple(group[1:]))


@bp.route("/log/")
def log() -> str:
    rows = group_log(app.orc.log.lines())
    entries_grouped = [(day, list(day_rows)) for day, day_rows in groupby(rows, key=lambda r: r.head.timestamp.date())]
    return render_template("log.html", entries_grouped=entries_grouped)


@bp.route("/api/schedule/<queue>/<id>/pause")
def pause(queue: str, id: str) -> dict[str, Any]:
    ActiveTrigger.set(m.Trigger(id, log_source=m.LogSource.MANUAL))
    paused = request.args.get("paused") == "1"
    job = next((job for job in api.fetch_jobs(m.QueueName(queue)) if job.id == id), None)
    if job is None or not api.set_job_paused(id, paused, m.QueueName(queue)):
        abort(404, "Unknown job")
    template = Message.TASK_PAUSED if paused else Message.TASK_UNPAUSED
    app.orc.log.write(m.Text(template, id=job.name or job.id, when=job.run_at.astimezone(config.settings.tz)))
    return {}


@bp.route("/api/schedule/<queue>/<id>/run")
def run_job(queue: str, id: str) -> dict[str, Any]:
    if not api.run_job_now(id, m.QueueName(queue)):
        abort(404, "Unknown job")
    return {}


@bp.route("/api/schedule/<queue>/<id>/cancel")
def cancel(queue: str, id: str) -> dict[str, Any]:
    if not api.cancel_job(id, m.QueueName(queue)):
        abort(404, "Unknown job")
    return {}


@bp.route("/presence/")
def presence() -> str:
    last_seen = api.last_seen()
    present = api.present_names()
    rows = [
        PresenceStatus(
            name=person.name,
            hostnames=sorted(host.host for host in person.hosts),
            last_seen=last_seen.get(person.name),
            present=person.name in present,
        )
        for person in config.people
    ]
    return render_template("presence.html", rows=rows, strip_suffix="." + config.settings.lan_domain)


def _device_command(kind: str, name: str, state: str) -> tuple[m.Text, m.DeviceCommand]:
    if not (device := config.devices.device(kind, name)):
        abort(404, "Unknown device")
    try:
        value = kernel_cast.state(state)
    except ValueError as exc:
        abort(400, str(exc))
    if device.kind == "AC" and value in (m.ON, m.OFF):
        value = m.AcState(power=value)
    if not isinstance(value, int):
        line = m.Text(Message.DEVICE_SET, name=device.label, state=state)
    elif device.kind in ("Chromecast", "USB"):
        line = m.Text(Message.DEVICE_SET_VOLUME, name=device.label, level=value)
    else:
        line = m.Text(Message.DEVICE_SET_LEVEL, name=device.label, level=value)
    return line, em.Command(m.Devices(device), value)


def _devices_api(entries: list[dict[str, str]]) -> dict[str, Any]:
    commands = [_device_command(e["kind"], e["name"], e["state"]) for e in entries]
    ActiveTrigger.set(m.Trigger("devices", log_source=m.LogSource.MANUAL))
    with ActiveThread.open():
        for line, _ in commands:
            app.orc.log.write(line)
        api.dispatch(tuple(command for _, command in commands), force=True)
    return {}


@bp.route("/api/device/<kind>/<name>")
def device_api(kind: str, name: str) -> dict[str, Any]:
    if (state := request.args.get("state")) is None:
        abort(400, "Missing state")
    return _devices_api([{"kind": kind, "name": name, "state": state}])


@bp.route("/api/devices", methods=["POST"])
def devices_api_batch() -> dict[str, Any]:
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("devices"), list):
        abort(400, 'Expected {"devices": [...]}')
    try:
        entries = [{"kind": d["kind"], "name": d["name"], "state": d["state"]} for d in body["devices"]]
    except KeyError, TypeError:
        abort(400, "Each device needs kind, name and state")
    return _devices_api(entries)


@bp.route("/api/room/<id>")
def room(id: str) -> dict[str, Any]:
    if id not in config.rooms:
        abort(404, "Unknown room")
    elif (state := request.args.get("state")) not in (m.ON, m.OFF, m.FOLLOW):
        abort(400, f"Unknown room state: {state}")
    ActiveTrigger.set(m.Trigger(id, log_source=m.LogSource.MANUAL))
    api.run_room(id, state)
    return {}


@bp.route("/api/presence/state")
def presence_state() -> dict[str, Any]:
    return {"present": bool(api.present_names())}


@bp.route("/api/presence/run")
def run_presence_check() -> dict[str, Any]:
    ActiveTrigger.set(m.Trigger("presence", log_source=m.LogSource.MANUAL))
    with ActiveThread.open():
        app.orc.log.write(m.Text(Message.PRESENCE_RESCAN))
        api.rescan_presence()
    return {}


@bp.route("/schedule/")
def schedule() -> str:
    jobs = sorted(api.fetch_jobs(m.Queue.IOT), key=lambda job: job.run_at)
    theme = api.current_theme_override()

    present_names = api.present_names()

    def row(job: Job[Any]) -> JobRow:
        iot_job = job.payload
        return JobRow(
            routine_id=iot_job.routine_id,
            name=iot_job.rule.name,
            absent=api.is_absent(iot_job.rule, present_names),
            weather=api.weather_active(iot_job.rule, job.run_at),
            presence=api.has_presence(iot_job.rule),
            skip_replay=m.SKIP_REPLAY_TAG in iot_job.rule.tags,
        )

    job_rows = {j.id: row(j) for j in jobs}
    jobs_grouped = [(day, list(js)) for day, js in groupby(jobs, key=lambda j: j.run_at.date())]

    return render_template(
        "schedule.html",
        jobs_grouped=jobs_grouped,
        theme=theme,
        themes=sorted(config.themes),
        durations=api.fetch_durations(),
        job_rows=job_rows,
    )


@bp.route("/api/schedule/theme", methods=["POST"])
def set_theme() -> dict[str, Any]:
    name = request.form["theme"]
    if name and name not in config.themes:
        abort(404, "Unknown theme")
    start = end = None
    if name:
        try:
            start = date.fromisoformat(request.form["start"])
            end = date.fromisoformat(request.form["end"])
        except ValueError:
            abort(400, "Start and end must be dates")
        if start > end:
            abort(400, "Start must not be after end")
    ActiveTrigger.set(m.Trigger(name or "theme", log_source=m.LogSource.MANUAL))
    api.apply_theme_change(name, start, end)
    return {}


@bp.route("/api/announce", methods=["POST"])
def announce() -> dict[str, Any]:
    text = request.form["text"]
    ActiveTrigger.set(m.Trigger("announce", log_source=m.LogSource.MANUAL))
    app.orc.log.write(m.Text(Message.ANNOUNCE, text=text))
    api.alert(m.Alarm.WARNING, text=m.Text.literal(text))
    return {}


@bp.route("/api/alert.mp4")
def alert_mp4() -> BaseResponse:
    return redirect(api.alert_video(request.args.get("text", "")))  # nosemgrep: python.flask.security.open-redirect.open-redirect


@bp.route("/api/push/key")
def push_key() -> dict[str, str]:
    return {"key": api.push_public_key()}


@bp.route("/api/push/subscribe", methods=["POST", "DELETE"])
def push_subscribe() -> dict[str, Any]:
    body = request.get_json()
    if request.method == "DELETE":
        api.unsubscribe_push(body["endpoint"])
    else:
        subscription = m.PushSubscription(body["endpoint"], body["keys"]["p256dh"], body["keys"]["auth"])
        ActiveTrigger.set(m.Trigger("notify", log_source=m.LogSource.SYSTEM))
        api.subscribe_push(subscription, greet=bool(body.get("greet")))
    return {}


@bp.route("/api/push/open")
def push_open() -> BaseResponse:
    url = request.args.get("url", "")  # nosemgrep: python.flask.security.open-redirect.open-redirect
    link = URL(url)
    host = link.host or ""
    if not any(host == h or host.endswith(f".{h}") for h in _LINK_HOSTS):
        abort(400)
    if host == "meet.google.com" and "Macintosh" in request.user_agent.string:
        return redirect(str(link.with_scheme("orc-chrome")))
    return redirect(url)


@bp.route("/api/actions")
def actions() -> dict[str, Any]:
    return api.actions()


@bp.route("/api/durations")
def durations() -> tuple[dict[str, Any], int]:
    delays = api.action_delays()
    stats = api.duration_stats()
    return {
        name: {"avg": round(avg, 3), "samples": samples, "delay": str(delays.get(name, timedelta()))}
        for name in stats.keys() | {name for name, delay in delays.items() if delay}
        for samples, avg in (stats.get(name, (0, 0.0)),)
    }, 200


def _app_name() -> str:
    internal = urlparse(config.settings.base_url).hostname if config.settings.base_url else None
    return "Orc Remote" if internal and request.host.split(":")[0] != internal else "Orc"


@cache
def _hooks_bundle(scripts: tuple[tuple[str, Path], ...]) -> str:
    gate = _STATIC / "hooks" / "are-you-sure.js"
    core = [gate, *(p for p in (_STATIC / "hooks").glob("*.js") if p != gate)]
    files = [(p.name, p) for p in core] + list(scripts)
    return "\n".join(['import * as orc from "/static/orc.js";', *(f"// --- {name}\n{{\n{path.read_text()}}}" for name, path in files)])


@cache
def _config_text(config_dir: str) -> str:
    return (Path(config_dir) / "config.ccfg").read_text()


def _with_dewpoint(attributes: dict[str, Any]) -> dict[str, Any]:
    try:
        value = api.dewpoint(float(attributes["temperature"]), float(attributes["humidity"]))
    except KeyError, TypeError, ValueError:
        return attributes
    return {**attributes, "dewpoint": round(value, 1)}


def _scheduled_queues(ctx: m.AppContext, now: datetime) -> list[tuple[str, datetime | None, list[tuple[datetime, str, str, str, bool]]]]:
    cards: list[tuple[str, datetime | None, list[tuple[datetime, str, str, str, bool]]]] = []
    for name, queue in sorted(ctx.scheduler.queues().items()):
        paused_since = queue.paused_at.astimezone(config.settings.tz) if queue.paused_at else None
        rows = []
        for job in sorted(ctx.scheduler.jobs(name), key=lambda job: job.run_at):
            when = job.run_at.astimezone(config.settings.tz)
            if paused_since and when <= now:
                state = "held, due"
            elif paused_since:
                state = "held"
            elif isinstance(job, CronJob):
                state = f"↻ {job.cron}"
            else:
                state = ""
            rows.append((when, job.id, job.name or job.id, state, not job.disable))
        cards.append((name, paused_since, rows))
    return cards


def _int_or_none(value: Any) -> int | None:
    return None if value is None else int(value)


def _to_level(state: object) -> int:
    if isinstance(state, int):
        return state
    return 100 if state == m.ON else 0


def _person(name: str) -> str:
    if name not in {person.name for person in config.people}:
        abort(404, f"Unknown person: {name}")
    return name


@dataclass(frozen=True)
class _Code:
    value: Any


class _HtmlFormatter(string.Formatter):
    @override
    def parse(self, format_string: str) -> Iterable[tuple[str, str | None, str | None, str | None]]:
        for literal, field, spec, conversion in super().parse(format_string):
            yield str(escape(literal)), field, spec, conversion

    @override
    def convert_field(self, value: Any, conversion: str | None) -> Any:
        return _Code(value) if conversion == "c" else super().convert_field(value, conversion)

    @override
    def format_field(self, value: Any, format_spec: str) -> str:
        match value:
            case _Code(inner):
                return f"<code>{escape(format(inner, format_spec))}</code>"
            case _:
                return str(escape(format(value, format_spec)))


_HTML = _HtmlFormatter()
