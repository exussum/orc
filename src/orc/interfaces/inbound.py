from datetime import datetime
from typing import Any

from orc import api, config
from orc import model as m
from orc.log import ActiveTrigger, Message


def on_message(topic: str, payload: bytes) -> None:
    api.receive_mqtt(topic, payload)


def on_heard(person: str, when: datetime) -> None:
    ActiveTrigger.set(m.Query("ble", log_source=m.LogSource.SYSTEM))
    api.mark_present([person], when)


def on_expired(*, queue: Any, job: Any, ctx: m.AppContext) -> None:
    ActiveTrigger.set(m.System("expired", log_source=m.LogSource.SYSTEM))
    ctx.log.write(Message.TASK_EXPIRED.format(id=job.name or job.id))


def on_cancelled(*, queue: Any, job: Any, ctx: m.AppContext) -> None:
    if job.id in config.ad_hoc_routines:
        ActiveTrigger.set(m.Manual(job.id, log_source=m.LogSource.MANUAL))
        ctx.log.write(Message.TASK_CANCELLED.format(id=job.name or job.id))


def rebuild_iot_cron() -> None:
    ActiveTrigger.set(m.Cron("iot", log_source=m.LogSource.SYSTEM))
    api.rebuild_iot_schedule()


def check_presence_cron() -> None:
    ActiveTrigger.set(m.Cron("presence", log_source=m.LogSource.SYSTEM))
    api.check_presence()


def refresh_tag_keys_cron() -> None:
    ActiveTrigger.set(m.Cron("findhub", log_source=m.LogSource.SYSTEM))
    api.refresh_tag_keys()


def refresh_stats_cron() -> None:
    api.refresh_retry_stats()
