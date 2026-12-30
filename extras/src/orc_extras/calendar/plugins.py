import dataclasses
import re
from datetime import datetime, timedelta, tzinfo
from itertools import chain, islice
from typing import NamedTuple

from yarl import URL

import orc_extras.calendar
from orc import model as m
from orc.kernel.grammar import Kind, array, integer, scalar
from orc.kernel.loader import load_plugin_config
from orc.log import ActiveTrigger
from orc_extras.calendar.api import MEETING_LINK, EventDestination, RecentEvent, glyph, record
from orc_extras.calendar.dal.interfaces import FeedService, Meeting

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
_LINK_FIELDS = ("X-GOOGLE-CONFERENCE", "X-MICROSOFT-SKYPETEAMSMEETINGURL", "URL", "LOCATION", "DESCRIPTION")
_ADDRESS = re.compile(r"^(?!.*://)(?=.*\d)(?=.*,)")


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
    def from_cal(cal: Meeting, feed: str, type: str, offset: timedelta, tz: tzinfo, theme: str | None) -> CalendarEvent:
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


SERIALIZERS: dict[str, Kind] = {
    "setting": scalar(
        Settings, types={"window_hours": integer, "max_events": integer, "warning_minutes": integer, "http_timeout": integer}
    ),
    "feed": array(Feed),
}


def link(cal: Meeting, tz: tzinfo) -> str:
    hits = (MEETING_LINK.search(str(cal.get(field, ""))) for field in _LINK_FIELDS)
    found = next((hit for hit in hits if hit), None)
    if found:
        return found.group()
    return str(GOOGLE_DAY_URL / f"{cal.start.astimezone(tz):%Y/%m/%d}")


def address(cal: Meeting) -> str:
    location = str(cal.get("LOCATION", "")).strip()
    if _ADDRESS.match(location):
        return location
    return ""


def schedule_cron(ctx: m.AppContext, crontab: str) -> None:
    ctx.scheduler.cron(schedule_events, crontab, id=CRON_ID, name="Calendar Cron", queue=m.Queue.FETCH)


def schedule_events(payload: None, *, ctx: m.AppContext) -> None:
    calendar = load_plugin_config(CONFIG, ctx.config, GRAMMAR, SERIALIZERS)
    settings: Settings = calendar.setting
    feeds: list[Feed] = calendar.feed
    _schedule(ctx.config.services_for(orc_extras.calendar.Services).feed, settings, feeds, ctx=ctx)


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
