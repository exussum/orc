from datetime import datetime
from typing import Any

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
            ActiveTrigger.set(m.Trigger(job.id, log_source=m.LogSource.MANUAL))
            ctx.log.write(m.Text(Message.TASK_CANCELLED, id=job.name or job.id))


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
