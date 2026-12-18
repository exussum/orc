"""Helpers shared by the core and extras suites."""

from datetime import UTC, datetime
from pathlib import Path

from orc_queue import api as oq

from orc import model as m
from orc.dal.scheduler import Scheduler

NOW = datetime(2024, 1, 1, 15, tzinfo=UTC)
EXTRAS_FIXTURE = Path(__file__).parent / "extras" / "fixture"


def texts(ctx: m.AppContext) -> list[str]:
    return [line.text for line in reversed(ctx.log.lines())]


def queued(ctx: m.AppContext, fn=None):
    jobs = [job for name in ctx.scheduler.queues() for job in ctx.scheduler.jobs(name)]
    return [job for job in jobs if fn is None or job.fn.fn is fn]


def plugin_config(plugin, name: str) -> dict[str, str]:
    return {plugin.CONFIG: (EXTRAS_FIXTURE / f"{name}.ccfg").read_text()}


def manual_coordinator(scheduler: Scheduler, ctx: m.AppContext) -> None:
    # pause_job, cancel and run read the coordinator that start() builds; tests never start the scheduler thread
    scheduler._coordinator = oq.ManualCoordinator(*scheduler.queues().values(), context=ctx)
