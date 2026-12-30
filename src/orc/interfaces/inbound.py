import threading
from datetime import datetime

from orc_queue import AnyJob, JobQueue

from orc import api, config
from orc import model as m
from orc.log import ActiveThread, ActiveTrigger, Message


def on_message(topic: str, payload: bytes) -> None:
    api.receive_mqtt(topic, payload)


def on_heard(person: str, when: datetime) -> None:
    if ActiveTrigger.get() is ActiveTrigger.DEFAULT and ActiveThread.get() is None:
        ActiveTrigger.set(m.Trigger("ble", log_source=m.LogSource.SYSTEM))
    api.mark_present([person], when)


def on_expired(*, queue: JobQueue[object], job: AnyJob[object], ctx: m.AppContext) -> None:
    with ActiveThread.fresh():
        ActiveTrigger.set(m.Trigger("expired", log_source=m.LogSource.SYSTEM))
        ctx.log.write(m.Text(Message.TASK_EXPIRED, id=job.name or job.id))


def on_cancelled(*, queue: JobQueue[object], job: AnyJob[object], ctx: m.AppContext) -> None:
    with ActiveThread.fresh():
        if job.id in config.ad_hoc_routines:
            ctx.log.write(m.Text(Message.TASK_CANCELLED, id=job.name or job.id))


# A repeating job that fails is logged once per streak of failures, keyed by its name, which every tick of a cron keeps.
_failing: set[str] = set()
_failing_lock = threading.Lock()  # the queue's lanes run on worker threads


def _repeat_key(job: AnyJob[object]) -> str | None:
    return (job.name or job.id) if m.is_cron(job) else None


def on_failed(*, queue: JobQueue[object], job: AnyJob[object], error: Exception, ctx: m.AppContext) -> None:
    key = _repeat_key(job)
    if key is not None:
        with _failing_lock:
            if key in _failing:
                return
            _failing.add(key)
    previous = ActiveTrigger.get()
    ActiveTrigger.set(m.Trigger("failed", log_source=m.LogSource.SYSTEM))
    try:
        ctx.log.write(m.Text(Message.TASK_FAILED, id=job.name or job.id, exc=str(error) or type(error).__name__))
    finally:
        ActiveTrigger.set(previous)


def on_succeeded(*, job: AnyJob[object], **_: object) -> None:
    key = _repeat_key(job)
    if key is not None:
        with _failing_lock:
            _failing.discard(key)


def rebuild_iot_cron(payload: None, *, ctx: m.AppContext) -> None:
    ActiveTrigger.set(m.Trigger("iot", log_source=m.LogSource.SYSTEM))
    api.rebuild_iot_schedule()


def check_presence_cron(payload: None, *, ctx: m.AppContext) -> None:
    ActiveTrigger.set(m.Trigger("presence", log_source=m.LogSource.SYSTEM))
    api.check_presence()


def refresh_tag_keys_cron(payload: None, *, ctx: m.AppContext) -> None:
    ActiveTrigger.set(m.Trigger("findhub", log_source=m.LogSource.SYSTEM))
    api.refresh_tag_keys()


def refresh_stats_cron(payload: None, *, ctx: m.AppContext) -> None:
    api.refresh_retry_stats()
