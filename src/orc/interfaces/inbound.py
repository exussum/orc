import threading
from datetime import datetime
from typing import Any

import orc_queue as oq

from orc import api, config
from orc import model as m
from orc.log import ActiveThread, ActiveTrigger, Message


def on_message(topic: str, payload: bytes) -> None:
    api.receive_mqtt(topic, payload)


def on_heard(person: str, when: datetime) -> None:
    # Called inside a run (a rescan's LAN sniff), the run's trigger and thread stay in force.
    if ActiveTrigger.get() is ActiveTrigger.DEFAULT and ActiveThread.get() is None:
        ActiveTrigger.set(m.Trigger("ble", log_source=m.LogSource.SYSTEM))
    api.mark_present([person], when)


def on_expired(*, queue: Any, job: Any, ctx: m.AppContext) -> None:
    with ActiveThread.fresh():
        ActiveTrigger.set(m.Trigger("expired", log_source=m.LogSource.SYSTEM))
        ctx.log.write(m.Text(Message.TASK_EXPIRED, id=job.name or job.id))


def on_cancelled(*, queue: Any, job: Any, ctx: m.AppContext) -> None:
    with ActiveThread.fresh():
        if job.id in config.ad_hoc_routines:
            ctx.log.write(m.Text(Message.TASK_CANCELLED, id=job.name or job.id))


# A repeating job that fails is logged once per streak of failures, keyed by its name, which every tick of a cron keeps.
_failing: set[str] = set()
_failing_lock = threading.Lock()  # the queue's lanes run on worker threads


def _repeat_key(job: Any) -> str | None:
    return (job.name or job.id) if isinstance(job, oq.CronJob) else None


def on_failed(*, queue: Any, job: Any, error: Exception, ctx: m.AppContext) -> None:
    # Runs on the worker that ran the job, after its RUNNING listener set the job's trigger and log thread: the line joins
    # that run. The trigger is the system's for the line only, and is put back after.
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


def on_succeeded(*, job: Any, **_: Any) -> None:
    key = _repeat_key(job)
    if key is not None:
        with _failing_lock:
            _failing.discard(key)


def rebuild_iot_cron() -> None:
    ActiveTrigger.set(m.Trigger("iot", log_source=m.LogSource.SYSTEM))
    api.rebuild_iot_schedule()


def check_presence_cron() -> None:
    ActiveTrigger.set(m.Trigger("presence", log_source=m.LogSource.SYSTEM))
    api.check_presence()


def refresh_tag_keys_cron() -> None:
    ActiveTrigger.set(m.Trigger("findhub", log_source=m.LogSource.SYSTEM))
    api.refresh_tag_keys()


def refresh_stats_cron() -> None:
    api.refresh_retry_stats()
