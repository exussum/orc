import dataclasses
import re
from datetime import datetime, timedelta
from itertools import chain, islice
from typing import Any, NamedTuple

from command_cfg import array, scalar
from orc_engine import cast
from yarl import URL

import orc_extras.calendar
from orc import model as m
from orc.kernel.loader import load_plugin_config
from orc.log import ActiveTrigger
from orc_extras.calendar.dal.interfaces import FeedService

CONFIG = "orc_extras/calendar"
GRAMMAR = """
setting <key> <value>
feed <name> <secret> [<theme>]
"""
WARNING = "warning"
ALARM = "alarm"
CRON_ID = "cal-cron"
REFRESH_ID = "cal-refresh"
QUEUE = m.QueueName("calendar")
CHOOSER_URL = URL("/api/calendar/choose/events")
GOOGLE_DAY_URL = URL("https://calendar.google.com/calendar/r/day")
MEETING_LINK = re.compile(r"""https?://([\w-]+\.)*(meet\.google\.com|zoom\.us|teams\.microsoft\.com)/[^\s<>"']*""")
RETENTION = timedelta(hours=1).total_seconds()
_LINK_FIELDS = ("X-GOOGLE-CONFERENCE", "X-MICROSOFT-SKYPETEAMSMEETINGURL", "URL", "LOCATION", "DESCRIPTION")
_ADDRESS = re.compile(r"^(?!.*://)(?=.*\d)(?=.*,)")
_EMOJI = re.compile(r"[\U0001F000-\U0001FAFF☀-➿]️?")
_GLYPHS = (
    (re.compile(r"standup|scrum"), "🧍"),
    (re.compile(r"office hours"), "🙋"),
    (re.compile(r"hiring|interview|debrief"), "🎤"),
    (re.compile(r"retro"), "🔁"),
    (re.compile(r"refinement|planning"), "🧩"),
    (re.compile(r"demo"), "🎬"),
    (re.compile(r"all hands"), "📣"),
    (re.compile(r"tech talk|workshop|enablement|training"), "📚"),
    (re.compile(r"reminder"), "⏰"),
    (re.compile(r"holiday"), "🏖️"),
    (re.compile(r"\bdoc\b|busy|hold|focus"), "📝"),
    (re.compile(r"happy hour|drinks"), "🍻"),
    (re.compile(r"lunch|dinner|breakfast"), "🍽️"),
    (re.compile(r"1:1|^\S+ / \S+"), "👥"),
    (re.compile(r"sync|weekly|monthly|leadership"), "🔄"),
)
_LINK_GLYPHS = {"meet.google.com": "🎥", "zoom.us": "💻", "teams.microsoft.com": "👥"}


class Log(m.LogSourceEnum):
    CALENDAR = "calendar"


class Settings(NamedTuple):
    cron: str
    window_hours: int
    max_events: int
    warning_minutes: int
    http_timeout: int


class Feed(NamedTuple):
    name: str
    secret: str
    theme: str | None = None


class EventDestination(NamedTuple):
    summary: str
    url: str
    address: str
    glyph: str


class RecentEvent(NamedTuple):
    title: str
    url: str
    address: str
    glyph: str
    fired: float


@dataclasses.dataclass
class CalendarEvent:
    uuid: str
    summary: str
    start: datetime
    end: datetime
    type: str
    url: str
    address: str
    theme: str | None

    @staticmethod
    def from_cal(cal: Any, feed: str, type: str, offset: timedelta, tz: Any, theme: str | None) -> CalendarEvent:
        return CalendarEvent(
            feed + " " + cal.uid.to_ical().decode() + " " + cal.start.astimezone(tz).isoformat() + " " + type,
            cal.summary.to_ical().decode("utf-8") if cal.summary else "(untitled)",
            cal.start.astimezone(tz) + offset,
            cal.end.astimezone(tz),
            type,
            link(cal, tz),
            address(cal),
            theme,
        )


@dataclasses.dataclass
class CalendarJob:
    event_type: str
    destination: EventDestination
    theme: str | None = None


SERIALIZERS: dict[str, scalar | array] = {
    "setting": scalar(
        Settings, types={"window_hours": cast.int, "max_events": cast.int, "warning_minutes": cast.int, "http_timeout": cast.int}
    ),
    "feed": array(Feed),
}
_events: list[RecentEvent] = []


def schedule_cron(ctx: m.AppContext, crontab: str) -> None:
    ctx.scheduler.cron(schedule_events, crontab, id=CRON_ID, name="Calendar Cron", queue=m.Queue.FETCH)


def schedule_events(payload: None, *, ctx: m.AppContext) -> None:
    calendar = load_plugin_config(CONFIG, ctx.config, GRAMMAR, SERIALIZERS)
    _schedule(ctx.config.services_for(orc_extras.calendar.Services).feed, calendar.setting, calendar.feed, ctx=ctx)


def link(cal: Any, tz: Any) -> str:
    hits = (MEETING_LINK.search(str(cal.get(field, ""))) for field in _LINK_FIELDS)
    found = next((hit for hit in hits if hit), None)
    if found:
        return found.group()
    return str(GOOGLE_DAY_URL / f"{cal.start.astimezone(tz):%Y/%m/%d}")


def address(cal: Any) -> str:
    location = str(cal.get("LOCATION", "")).strip()
    if _ADDRESS.match(location):
        return location
    return ""


def glyph(summary: str, url: str) -> str:
    if found := _EMOJI.search(summary):
        return found.group()
    title = summary.lower()
    for pattern, symbol in _GLYPHS:
        if pattern.search(title):
            return symbol
    host = URL(url).host or ""
    return next((symbol for domain, symbol in _LINK_GLYPHS.items() if host.endswith(domain)), "📅")


def is_meeting(url: str) -> bool:
    return bool(MEETING_LINK.fullmatch(url))


def opener(url: str) -> str:
    if is_meeting(url):
        return str(URL("/api/push/open").with_query(url=url))
    return url


def record(event: RecentEvent) -> None:
    _events[:] = [e for e in _events if e.fired >= event.fired - RETENTION]
    _events.append(event)


def fetch_recent(now: float) -> list[RecentEvent]:
    return sorted((e for e in _events if e.fired >= now - RETENTION), key=lambda e: e.fired, reverse=True)


def _schedule(backend: FeedService, settings: Settings, feeds: list[Feed], *, ctx: m.AppContext) -> None:
    now: datetime = ctx.api.local_now()
    tz = ctx.config.settings.tz
    events_by_id: dict[str, CalendarEvent] = {}
    for name, secret, theme in feeds:
        url = ctx.config.secrets.other[secret]
        events = list(
            islice(backend.fetch_ical(now, timedelta(hours=settings.window_hours), url, settings.http_timeout), settings.max_events)
        )
        warning_events = (CalendarEvent.from_cal(e, name, WARNING, timedelta(minutes=-settings.warning_minutes), tz, theme) for e in events)
        alarm_events = (CalendarEvent.from_cal(e, name, ALARM, timedelta(), tz, theme) for e in events)
        events_by_id.update({e.uuid: e for e in chain(alarm_events, warning_events) if e.start >= now})

    for job in ctx.api.fetch_jobs(QUEUE):
        if job.id not in events_by_id:
            ctx.scheduler.cancel(job.id, QUEUE)

    for id, event in events_by_id.items():
        ctx.scheduler.once(
            _run_event,
            event.start,
            CalendarJob(
                event.type,
                EventDestination(event.summary, event.url, event.address, glyph(event.summary, event.url)),
                event.theme,
            ),
            id=id,
            name=event.summary if event.type == ALARM else f"{event.summary} ({event.type})",
            queue=QUEUE,
        )


def _run_event(payload: CalendarJob, *, ctx: m.AppContext) -> None:
    summary = payload.destination.summary
    ActiveTrigger.set(m.Trigger(summary, log_source=Log.CALENDAR))
    if payload.theme and payload.theme != ctx.api.calculate_theme(ctx.api.local_now().date()):
        return
    if payload.event_type == WARNING:
        ctx.api.alert(m.Alarm.ATTENTION, path=ctx.api.DEFAULT_ALERT_PATH)
    else:
        destination = payload.destination
        record(RecentEvent(*destination, ctx.api.local_now().timestamp()))
        link = str(CHOOSER_URL.with_query(title=summary, url=destination.url, address=destination.address))
        ctx.log.write(m.Text.literal(summary), notification=m.Notification(("calendar",), link), link=link)
        ctx.api.alert(m.Alarm.ATTENTION, text=m.Text.literal(summary))
