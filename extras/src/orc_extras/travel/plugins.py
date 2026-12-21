import re
from datetime import datetime, time, timedelta
from typing import Any

from orc_engine import cast

import orc_extras.travel
from orc import model as m
from orc.log import ActiveTrigger
from orc.model import Alarm, AppContext
from orc_extras.travel.model import Arrival, Extra, Log, Runtime, Schedule, TravelJob

LATE = "You're running late for {target}. Leaving now, you'll arrive around {eta:%I:%M %p}."
LEAVE = "Time to leave for {target}."

_FLIGHT_RE = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9]{2,3}\s?\d{1,4}$")
_REFRESH_INTERVAL = timedelta(minutes=10)
_REFRESH_HORIZON = timedelta(hours=2)
QUEUE = m.QueueName("travel")


def runtime(ctx: AppContext) -> Runtime:
    return cast.instance(ctx.plugin_state[orc_extras.travel], Runtime)


def is_flight(value: str) -> bool:
    return bool(_FLIGHT_RE.match(value.strip()))


def available_extras(ctx: AppContext) -> list[Extra]:
    return list(runtime(ctx).extras)


def place_names(ctx: AppContext) -> list[str]:
    return [p.name for p in runtime(ctx).places]


def resolve_place(ctx: AppContext, dest: str | None) -> str | None:
    for p in runtime(ctx).places if dest else ():
        if p.name == dest:
            return p.address
    return dest


def schedule(ctx: AppContext, job: TravelJob) -> None:
    # First poll a few seconds out, not at `now`: an execute-immediately job is briefly
    # absent from the jobstore while run_job runs, so a create-then-list would miss it.
    _reschedule(ctx, job, ctx.api.local_now() + timedelta(seconds=5))


def next_run(rt: Runtime, job: TravelJob, now: datetime, arrival: Arrival | None) -> Schedule:
    """The leave time (None until the leave day) and when to next fire: midnight of
    the leave day until it arrives, then 2 hours before the leave, then every 10
    minutes, then None once within 10 minutes of the leave."""
    if arrival is None:
        return Schedule(None, datetime.combine(job.arrive.astimezone(now.tzinfo).date(), time.min, tzinfo=now.tzinfo))
    lead = rt.drive.drive_minutes(rt.tomtom_key, rt.origin, arrival.where, rt.settings.http_timeout)
    lead += sum(e.minutes for e in rt.extras if e.name in job.extras)
    lead += rt.settings.buffer_minutes
    leave_at = arrival.when - timedelta(minutes=lead)
    remaining = leave_at - now
    if remaining < timedelta(0):
        return Schedule(leave_at, None, late=True, eta=now + timedelta(minutes=lead))
    elif remaining <= _REFRESH_INTERVAL:
        return Schedule(leave_at, None)
    elif remaining <= _REFRESH_HORIZON:
        return Schedule(leave_at, now + _REFRESH_INTERVAL)
    else:
        return Schedule(leave_at, leave_at - _REFRESH_HORIZON)


def evaluate(ctx: AppContext, job: TravelJob, tz: Any, now: datetime) -> tuple[Arrival | None, Schedule]:
    """Run a live aviation or TomTom lookup and compute the resulting Schedule in one pass,
    so a bad flight number or an unroutable destination is caught immediately instead of
    failing invisibly in the background. Flight data isn't available until the day of
    arrival, so a future-dated flight gets no arrival check yet (Schedule(None, midnight))."""
    rt = runtime(ctx)
    if job.iata and now.date() != job.arrive.astimezone(tz).date():
        arrival = None
    else:
        try:
            arrival = _arrival(rt, job, tz)
        except Exception as exc:
            raise ValueError(f"Couldn't verify flight {job.iata}: {exc}") from exc
    try:
        sched = next_run(rt, job, now, arrival)
    except Exception as exc:
        raise ValueError(f"Couldn't get a travel time to '{arrival.where if arrival else job.destination}': {exc}") from exc
    return arrival, sched


def run_job(payload: TravelJob, *, ctx: AppContext) -> None:
    tz, now = ctx.config.settings.tz, ctx.api.local_now()
    try:
        arrival, sched = evaluate(ctx, payload, tz, now)
        if arrival:
            payload.arrive = arrival.when
    except ValueError as exc:
        ActiveTrigger.set(m.Trigger(payload.summary, log_source=Log.TRAVEL))
        ctx.log.write(m.Text.literal(str(exc)))
        _reschedule(ctx, payload, now + _REFRESH_INTERVAL)
        return
    payload.leave_at, payload.late, payload.eta = sched.leave_at, sched.late, sched.eta
    if sched.next_fire:
        _reschedule(ctx, payload, sched.next_fire)
    elif arrival:
        _alert(ctx, payload, arrival, sched, tz)


def _alert(ctx: AppContext, job: TravelJob, arrival: Arrival, sched: Schedule, tz: Any) -> None:
    message = _leave_message(job, arrival, sched, tz)
    ActiveTrigger.set(m.Trigger(job.summary, log_source=Log.TRAVEL))
    ctx.log.write(message)
    ctx.api.alert(Alarm.WARNING, text=message)


def _leave_message(job: TravelJob, arrival: Arrival, sched: Schedule, tz: Any) -> m.Text:
    target = _target(job, arrival)
    if job.late and sched.eta:
        return m.Text(LATE, target=target, eta=sched.eta.astimezone(tz))
    return m.Text(LEAVE, target=target)


def _target(job: TravelJob, arrival: Arrival) -> str:
    if job.iata:
        return arrival.where + (f", Terminal {arrival.terminal}" if arrival.terminal else "")
    return job.place or job.destination


def _arrival(rt: Runtime, job: TravelJob, tz: Any) -> Arrival:
    if job.iata:
        when = (job.arrive if job.arrive.tzinfo else job.arrive.replace(tzinfo=tz)).astimezone(tz)
        arrive, where, terminal = rt.flight.arrival(rt.aerodatabox_key, job.iata, when, job.airport, rt.settings.http_timeout)
    else:
        arrive, where, terminal = job.arrive, job.destination, None
    return Arrival(arrive if arrive.tzinfo else arrive.replace(tzinfo=tz), where, terminal)


def _reschedule(ctx: AppContext, job: TravelJob, when: datetime) -> None:
    ctx.scheduler.once(run_job, when, job, id=f"{job.summary}@{job.arrive.isoformat()}", queue=QUEUE)
