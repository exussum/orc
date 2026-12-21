from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import icalendar
import pytest
from flask import Flask
from orc_engine import cast
from orc_extras import calendar
from orc_extras.calendar import api, plugins, web
from orc_extras.calendar.api import EventDestination, RecentEvent
from orc_extras.calendar.plugins import ALARM, CONFIG, GRAMMAR, SERIALIZERS, WARNING, CalendarJob, Feed, address, link

import orc.interfaces.web
from orc import model as m
from orc.kernel.declarations import Declarations
from orc.kernel.loader import load_plugin_config
from tests.harness import plugin_config, queued, render, texts

TZ = ZoneInfo("America/New_York")
START = datetime(2026, 1, 6, 1, tzinfo=ZoneInfo("UTC"))
DAY_LINK = "https://calendar.google.com/calendar/r/day/2026/01/05"
ZOOM = "https://zoom.us/j/1"
MEET = "https://meet.google.com/abc-defg-hij"
A = EventDestination("A", ZOOM, "", "💻")
B = EventDestination("B", MEET, "", "🎥")
ADDRESS = "1 Main St, Springfield, IL 62701"
CHOOSER_LINK = "/api/calendar/choose/events?title=A&url=https://zoom.us/j/1&address="


def _event(**fields):
    event = icalendar.Event()
    for name, value in fields.items():
        event.add(name.replace("_", "-"), value)
    return event


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (
            _event(x_google_conference="https://meet.google.com/abc-defg-hij", description="Join: https://zoom.us/j/1"),
            "https://meet.google.com/abc-defg-hij",
        ),
        (_event(location="https://zoom.us/j/123?pwd=x", description="Dial-in"), "https://zoom.us/j/123?pwd=x"),
        (_event(location="Room 4", description='Join <a href="https://zoom.us/j/9">here</a>'), "https://zoom.us/j/9"),
        (
            _event(
                location="Microsoft Teams Meeting",
                description="Need help? <https://aka.ms/JoinTeamsMeeting> Join now <https://teams.microsoft.com/l/meetup-join/19%3a1>",
            ),
            "https://teams.microsoft.com/l/meetup-join/19%3a1",
        ),
        (
            _event(x_microsoft_skypeteamsmeetingurl="https://teams.microsoft.com/l/meetup-join/2", description="https://aka.ms/x"),
            "https://teams.microsoft.com/l/meetup-join/2",
        ),
        (_event(dtstart=START, description="Agenda: https://docs.example/notes"), DAY_LINK),
        (_event(description="https://[bad then https://zoom.us/j/5"), "https://zoom.us/j/5"),
        (_event(dtstart=START, description="No link here"), DAY_LINK),
        (_event(dtstart=START), DAY_LINK),
    ],
    ids=[
        "meet-first",
        "location",
        "description-html",
        "teams-description",
        "teams-field",
        "other-link",
        "malformed-first",
        "no-link",
        "empty",
    ],
)
def test_link_prefers_meeting_host(event, expected):
    assert link(event, TZ) == expected


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (_event(location=ADDRESS), ADDRESS),
        (_event(location="Room 4"), ""),
        (_event(location="Microsoft Teams Meeting"), ""),
        (_event(location=ZOOM), ""),
        (_event(), ""),
    ],
    ids=["street", "room", "teams", "link", "none"],
)
def test_address_needs_number_and_comma(event, expected):
    assert address(event) == expected


def _timed_event(summary, start_minutes, length_minutes, url):
    start = START + timedelta(minutes=start_minutes)
    event = _event(uid=summary, summary=summary, dtstart=start, location=url)
    if length_minutes:
        event.add("dtend", start + timedelta(minutes=length_minutes))
    return event


def test_floating_event_takes_window_tz():
    from unittest.mock import patch

    from orc_extras.calendar.dal import ical

    ics = b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:a\nSUMMARY:Floating\nDTSTART:20260106T090000\nDURATION:PT30M\nEND:VEVENT\nEND:VCALENDAR\n"
    start = datetime(2026, 1, 6, 1, tzinfo=TZ)
    with patch.object(ical.requests, "get", return_value=SimpleNamespace(content=ics)):
        (event,) = ical.fetch_ical(start, timedelta(hours=20), "https://feed.example/a.ics", 1)
    assert (event.start, event.end) == (datetime(2026, 1, 6, 9, tzinfo=TZ), datetime(2026, 1, 6, 9, 30, tzinfo=TZ))


def test_each_occurrence_gets_jobs(rebuild, ctx):
    rebuild([_timed_event("A", 0, 30, ZOOM), _timed_event("A", 720, 30, ZOOM)])
    ids = {job.id for job in queued(ctx)}
    assert len(ids) == 3


def test_event_without_summary_untitled(rebuild):
    assert rebuild([_event(uid="A", dtstart=START, dtend=START + timedelta(minutes=30))]) == {
        "(untitled)": EventDestination("(untitled)", DAY_LINK, "", "📅")
    }


@pytest.fixture
def rebuild(ctx, monkeypatch):
    ctx.scheduler.queue(plugins.QUEUE, lane=m.Lane.DEVICES)  # setup() does this at boot
    ctx.api.local_now.side_effect = lambda: START
    ctx.api.calculate_theme.return_value = "work day"
    ctx.api.fetch_jobs.return_value = []
    monkeypatch.setattr(orc.config, "settings", orc.config.settings._replace(tz=TZ))
    ctx.config.secrets.other = {"ICS_URL": "https://feed.example/a.ics"}
    settings = SimpleNamespace(window_hours=20, max_events=50, warning_minutes=2, http_timeout=1)

    def run(events):
        plugins._schedule(SimpleNamespace(fetch_ical=lambda *args: iter(events)), settings, [("work", "ICS_URL", "work day")], ctx=ctx)
        jobs = [job.payload for job in queued(ctx)]
        return {job.destination.summary: job.destination for job in jobs if job.event_type == ALARM}

    return run


@pytest.mark.parametrize(
    "current_theme, job, runs",
    [
        ("day off", CalendarJob(ALARM, A, "work day"), False),
        ("work day", CalendarJob(ALARM, A, "work day"), True),
        ("day off", CalendarJob(ALARM, A), True),
    ],
    ids=["alarm_skipped_outside_its_theme", "alarm_runs_under_its_theme", "feed_without_theme_runs_under_any_theme"],
)
def test_alarm_theme(ctx, current_theme, job, runs):
    ctx.api.calculate_theme.return_value = current_theme
    plugins._run_event(job, ctx=ctx)
    assert len(texts(ctx)) == (1 if runs else 0)


def test_alarm_links_choice_page(ctx):
    plugins._run_event(CalendarJob(ALARM, A), ctx=ctx)
    [line] = ctx.log.lines()
    assert line.notified
    assert m.Link(CHOOSER_LINK) in line.metadata


@pytest.fixture(autouse=True)
def calendar_events(ctx, monkeypatch):
    ctx.api.local_now.side_effect = lambda: START
    monkeypatch.setattr(api, "_events", [])


def test_recorded_events_drop_after_hour():
    api.record(RecentEvent("Old", ZOOM, "", "💻", (START - timedelta(hours=2)).timestamp()))
    api.record(RecentEvent("New", ZOOM, "", "💻", START.timestamp()))
    assert [e.title for e in api.fetch_recent(START.timestamp())] == ["New"]


def test_fetch_hides_hour_old_events():
    api.record(RecentEvent("Late", ZOOM, "", "💻", (START - timedelta(minutes=30)).timestamp()))
    assert api.fetch_recent((START + timedelta(minutes=31)).timestamp()) == []


def test_alarm_recorded(ctx):
    plugins._run_event(CalendarJob(ALARM, A), ctx=ctx)
    assert api.fetch_recent(START.timestamp()) == [RecentEvent("A", ZOOM, "", "💻", START.timestamp())]


def test_warning_not_recorded(ctx):
    plugins._run_event(CalendarJob(WARNING, A), ctx=ctx)
    assert api.fetch_recent(START.timestamp()) == []


def test_theme_skipped_alarm_not_recorded(ctx):
    ctx.api.calculate_theme.return_value = "day off"
    plugins._run_event(CalendarJob(ALARM, A, "work day"), ctx=ctx)
    assert api.fetch_recent(START.timestamp()) == []


@pytest.fixture
def flask_client(ctx):
    app = Flask(__name__, template_folder=str(Path(orc.interfaces.web.__file__).parent.parent / "templates"))
    app.register_blueprint(orc.interfaces.web.bp)
    app.register_blueprint(web.calendar_bp, url_prefix="/api/calendar/choose")
    app.orc = ctx  # type: ignore[attr-defined]
    return app.test_client()


def test_choose_page_lists_recent_above_upcoming(flask_client, ctx):
    api.record(RecentEvent("Fired", ZOOM, "", "💻", START.timestamp()))
    ctx.api.fetch_jobs.return_value = [SimpleNamespace(payload=CalendarJob(ALARM, B), run_at=START + timedelta(hours=1))]
    html = flask_client.get("/api/calendar/choose/").get_data(as_text=True)
    assert html.index("Last hour") < html.index(">Fired</span></a>") < html.index("Tuesday, January 6") < html.index(">B</span></a>")


def test_choose_page_opens_meetings_via_push_open(flask_client):
    html = flask_client.get(f"/api/calendar/choose/events?title=A&url={ZOOM}&address=&title=B&url={DAY_LINK}&address=").get_data(
        as_text=True
    )
    assert 'href="/api/push/open?url=https://zoom.us/j/1" title="A">' in html
    assert f'href="{DAY_LINK}" title="B">' in html
    assert "<iframe" not in html


def test_choose_page_groups_alarms_by_day(flask_client, ctx):
    def job(kind, destination, hours):
        return SimpleNamespace(payload=CalendarJob(kind, destination), run_at=START + timedelta(hours=hours))

    ctx.api.fetch_jobs.return_value = [job(ALARM, B, 30), job(ALARM, A, 1)]
    html = flask_client.get("/api/calendar/choose/").get_data(as_text=True)
    assert html.index("Tuesday, January 6") < html.index(">A</span></a>") < html.index("Wednesday, January 7") < html.index(">B</span></a>")
    assert html.count('<span class="truncate">') == 2


def test_choose_page_says_if_nothing_sched(flask_client, ctx):
    ctx.api.fetch_jobs.return_value = []
    assert "No calendar events." in flask_client.get("/api/calendar/choose/").get_data(as_text=True)


def test_choose_page_maps_address(flask_client):
    html = flask_client.get(f"/api/calendar/choose/events?title=A&url={DAY_LINK}&address={ADDRESS}").get_data(as_text=True)
    assert 'src="https://www.google.com/maps?q=1+Main+St,+Springfield,+IL+62701&amp;output=embed"' in html


def test_choose_page_skips_map_for_meeting(flask_client):
    html = flask_client.get(f"/api/calendar/choose/events?title=A&url={ZOOM}&address={ADDRESS}").get_data(as_text=True)
    assert "<iframe" not in html


def _run_due(queue, ctx):
    for _ in range(20):
        with queue.coordinator_lock:
            job = queue.pop()
        if job is None:
            return
        job.fn(job.payload, ctx=ctx)


def test_same_alarm_rescheduled_chimes_once(frozen_clock, ctx):
    start = datetime(2026, 1, 6, 1, tzinfo=UTC)
    frozen_clock.move_to(start)
    ctx.api.local_now.side_effect = lambda: datetime.now(UTC)  # follow the frozen clock, not the fixture's START
    ctx.api.calculate_theme.return_value = None
    ctx.scheduler.queue(plugins.QUEUE, lane=m.Lane.DEVICES)  # setup() does this at boot
    queue = ctx.scheduler.queues()[plugins.QUEUE]
    ctx.api.fetch_jobs.side_effect = lambda name: ctx.scheduler.jobs(plugins.QUEUE)
    ctx.config.secrets.other = {"ICS": "https://feed.example/a.ics"}
    ical = icalendar.Event()
    ical.add("uid", "A")
    ical.add("summary", "Standup")
    ical.add("dtstart", start)
    ical.add("dtend", start + timedelta(minutes=30))
    settings = SimpleNamespace(window_hours=20, max_events=50, warning_minutes=2, http_timeout=1)
    backend = SimpleNamespace(fetch_ical=lambda *args: iter([ical]))

    def chimes():
        return [c for c in ctx.api.alert.call_args_list if "text" in c.kwargs and render(c.kwargs["text"]) == "Standup"]

    plugins._schedule(backend, settings, [("work", "ICS", None)], ctx=ctx)
    frozen_clock.move_to(start + timedelta(seconds=1))
    _run_due(queue, ctx)
    frozen_clock.move_to(start + timedelta(minutes=1))
    plugins._schedule(backend, settings, [("work", "ICS", None)], ctx=ctx)
    _run_due(queue, ctx)
    assert len(chimes()) == 1


def test_calendar_declares_feeds_as_urls():
    builder = Declarations(plugin_configs=plugin_config(calendar, "calendar"))
    calendar.declare(builder)
    assert builder.secrets == {"ICS_URL": cast.url, "ICS_URL_PERSONAL": cast.url}


def test_calendar_cfg_loads(ctx):
    ctx.config.plugin_configs = plugin_config(calendar, "calendar")
    loaded = load_plugin_config(CONFIG, ctx.config, GRAMMAR, SERIALIZERS)
    assert loaded.setting == calendar.plugins.Settings(
        backend="orc_extras.calendar.dal.stub",
        cron="10,25,40,55 8-21 * * *",
        window_hours=20,
        max_events=50,
        warning_minutes=2,
        http_timeout=120,
    )
    assert loaded.feed == [
        Feed("work", "ICS_URL", "work day"),
        Feed("personal", "ICS_URL_PERSONAL", "day off"),
        Feed("backup", "ICS_URL", None),
    ]
