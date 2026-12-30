from itertools import groupby
from typing import TYPE_CHECKING, cast

from flask import Blueprint, current_app, redirect, render_template, request, url_for
from werkzeug.wrappers import Response
from yarl import URL

from orc import model as m
from orc_extras.calendar import api, plugins
from orc_extras.calendar.api import EventDestination
from orc_extras.calendar.plugins import ALARM, CalendarJob

if TYPE_CHECKING:
    from orc.interfaces.web import OrcFlask

calendar_bp = Blueprint("calendar", __name__, template_folder="templates")
app = cast("OrcFlask", current_app)
MAP_URL = URL("https://www.google.com/maps")

Card = tuple[str, str, str, str]


@calendar_bp.get("/")
def index() -> str:
    last_hour = [_card(EventDestination(e.title, e.url, e.address, e.glyph)) for e in api.fetch_recent(app.orc.api.local_now().timestamp())]
    alarms = sorted(app.orc.api.fetch_jobs(plugins.QUEUE, _is_alarm), key=m.run_at)
    days: list[tuple[str, list[Card]]] = [
        (f"{day:%A, %B %-d}", [_card(cast(CalendarJob, j.payload).destination) for j in day_jobs])
        for day, day_jobs in groupby(alarms, key=m.run_day)
    ]
    if last_hour:
        days.insert(0, ("Last hour", last_hour))
    return render_template("calendar/choose.html", days=days, refresh=url_for("calendar.refresh"))


@calendar_bp.get("/refresh")
def refresh() -> Response:
    app.orc.scheduler.once(
        plugins.schedule_events, app.orc.api.local_now(), id=plugins.REFRESH_ID, name="Calendar Refresh", queue=m.Queue.FETCH
    )
    app.orc.log.write(m.Text("Calendar refreshed"))
    return redirect(url_for("calendar.index"))


@calendar_bp.get("/events")
def events() -> str:
    fields = zip(request.args.getlist("title"), request.args.getlist("url"), request.args.getlist("address"), strict=False)
    destinations = [EventDestination(title, url, address, api.glyph(title, url)) for title, url, address in fields]
    days: list[tuple[None, list[Card]]] = [(None, [_card(d) for d in destinations])]
    return render_template("calendar/choose.html", days=days)


def _is_alarm(payload: object) -> bool:
    return isinstance(payload, CalendarJob) and payload.event_type == ALARM


def _card(destination: EventDestination) -> Card:
    return destination.summary, api.opener(destination.url), _map(destination.url, destination.address), destination.glyph


def _map(url: str, address: str) -> str:
    if address and not api.is_meeting(url):
        return str(MAP_URL.with_query(q=address, output="embed"))
    return ""
