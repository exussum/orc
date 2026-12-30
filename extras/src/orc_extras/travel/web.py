from datetime import datetime
from typing import TYPE_CHECKING, TypedDict, cast

from flask import Blueprint, current_app, request

from orc_extras.travel import plugins
from orc_extras.travel.model import Submission, TravelJob

if TYPE_CHECKING:
    from orc.interfaces.web import OrcFlask

travel_bp = Blueprint("travel", __name__)
app = cast("OrcFlask", current_app)


class _Request(TypedDict, total=False):
    target: str | None
    arrive: str | None
    extras: list[str]


def _arrive(trip: tuple[str, TravelJob]) -> datetime:
    return trip[1].arrive


@travel_bp.get("/")
def upcoming() -> dict[str, object]:
    trips = sorted(((j.id, cast(TravelJob, j.payload)) for j in app.orc.scheduler.jobs(plugins.QUEUE)), key=_arrive)
    return {
        "jobs": [
            {
                "id": job_id,
                "summary": trip.summary,
                "arrive": trip.arrive.isoformat(),
                "airport": trip.airport,
                "leave_at": trip.leave_at.isoformat() if trip.leave_at else None,
                "late": trip.late,
                "eta": trip.eta.isoformat() if trip.eta else None,
            }
            for job_id, trip in trips[:3]
        ],
        "extras": [{"name": e.name, "minutes": e.minutes} for e in plugins.available_extras(app.orc)],
        "places": plugins.place_names(app.orc),
    }


@travel_bp.post("/")
def create() -> tuple[dict[str, object], int]:
    ctx = app.orc
    sent: _Request | None = request.get_json(silent=True)
    data: _Request = sent or {}
    target = (data.get("target") or "").strip()
    if plugins.is_flight(target):
        flight, destination = target.replace(" ", "").upper(), None
    else:
        flight, destination = None, (target or None)
    arrive = data.get("arrive")
    sub = Submission(
        plugins.resolve_place(ctx, destination),
        datetime.fromisoformat(arrive) if arrive else None,
        flight,
        data.get("extras", []),
        destination,
    )
    try:
        job = TravelJob.from_submission(sub)
        arrival, sched = plugins.evaluate(ctx, job, ctx.config.settings.tz, ctx.api.local_now())
        if arrival is not None:
            job.arrive = arrival.when
        job.leave_at, job.late, job.eta = sched.leave_at, sched.late, sched.eta
    except ValueError as exc:
        return {"error": str(exc)}, 400
    plugins.schedule(ctx, job)
    return {
        "id": job.summary,
        "leave_at": job.leave_at.isoformat() if job.leave_at else None,
        "late": job.late,
        "eta": job.eta.isoformat() if job.eta else None,
    }, 201


@travel_bp.delete("/<jid>")
def delete(jid: str) -> tuple[dict[str, str] | str, int]:
    if not app.orc.scheduler.cancel(jid, plugins.QUEUE):
        return {"error": "not found"}, 404
    return "", 204
