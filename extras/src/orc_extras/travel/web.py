from datetime import datetime

from flask import Blueprint, request
from orc_engine import cast

from orc.interfaces.web import context
from orc_extras.travel import api
from orc_extras.travel.model import Submission, TravelJob

travel_bp = Blueprint("travel", __name__)


@travel_bp.get("/")
def upcoming() -> dict:
    trips = sorted(((j.id, cast.instance(j.payload, TravelJob)) for j in context().scheduler.jobs(api.QUEUE)), key=lambda t: t[1].arrive)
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
        "extras": [{"name": e.name, "minutes": e.minutes} for e in api.available_extras(context())],
        "places": api.place_names(context()),
    }


@travel_bp.post("/")
def create() -> tuple[dict, int]:
    ctx = context()
    data = request.get_json(silent=True) or {}
    target = (data.get("target") or "").strip()
    if api.is_flight(target):
        flight, destination = target.replace(" ", "").upper(), None
    else:
        flight, destination = None, (target or None)
    sub = Submission(
        api.resolve_place(ctx, destination),
        datetime.fromisoformat(data["arrive"]) if data.get("arrive") else None,
        flight,
        data.get("extras", []),
        destination,
    )
    try:
        job = TravelJob.from_submission(sub)
        arrival, sched = api.evaluate(ctx, job, ctx.config.settings.tz, ctx.api.local_now())
        if arrival is not None:
            job.arrive = arrival.when
        job.leave_at, job.late, job.eta = sched.leave_at, sched.late, sched.eta
    except ValueError as exc:
        return {"error": str(exc)}, 400
    api.schedule(ctx, job)
    return {
        "id": job.summary,
        "leave_at": job.leave_at.isoformat() if job.leave_at else None,
        "late": job.late,
        "eta": job.eta.isoformat() if job.eta else None,
    }, 201


@travel_bp.delete("/<jid>")
def delete(jid: str) -> tuple[dict | str, int]:
    if not context().scheduler.cancel(jid, api.QUEUE):
        return {"error": "not found"}, 404
    return "", 204
