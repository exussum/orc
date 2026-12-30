import linecache
import tracemalloc
from collections.abc import Sequence
from datetime import datetime, timedelta
from itertools import pairwise, starmap
from typing import NamedTuple

import psutil
from orc_engine import cast

import orc_extras.memleak
from orc.model import AppContext
from orc_extras.memleak.model import Sample, Size, State

CRON_ID = "memleak-cron"
HISTORY = 48
IMPORT_MACHINERY = ("importlib", "<frozen abc>", "/abc.py", "/enum.py", "/dataclasses.py", "/re/_compiler.py", "/typing.py")
ROWS = 25


class Row(NamedTuple):
    location: str
    kb: float
    kb_per_hour: float
    grown: int
    intervals: int
    since_boot_kb: float


def schedule_cron(ctx: AppContext, minute: int) -> None:
    ctx.scheduler.cron(_run_snapshot, f"{minute} * * * *", id=CRON_ID, name="Memory Cron")


def sample(now: datetime) -> Sample:
    rss = psutil.Process().memory_info().rss
    heap = tracemalloc.get_traced_memory()[0]
    tracer = tracemalloc.get_tracemalloc_memory()
    sizes: dict[str, int] = {}
    snapshot = tracemalloc.take_snapshot().filter_traces(
        [tracemalloc.Filter(False, f) for f in (__file__, tracemalloc.__file__, linecache.__file__)]
    )
    for stat in snapshot.statistics("lineno"):
        key = _location(stat.traceback[0])
        sizes[key] = sizes.get(key, 0) + stat.size
    return Sample(now, tuple(starmap(Size, sizes.items())), rss, heap, tracer)


def rank(history: Sequence[Sample], threshold_kb: float) -> list[Row]:
    first, last = history[0], history[-1]
    sizes = [dict(each.sizes) for each in history]
    hours = max((last.taken - first.taken).total_seconds() / 3600, 1)
    rows = []
    for key, size in last.sizes:
        since_boot = size - sizes[0].get(key, 0)
        if since_boot < threshold_kb * 1024:
            continue
        grown = sum(1 for a, b in pairwise(sizes) if b.get(key, 0) > a.get(key, 0))
        rows.append(Row(key, size / 1024, since_boot / 1024 / hours, grown, len(history) - 1, since_boot / 1024))
    rows.sort(key=lambda r: (r.grown, r.kb_per_hour), reverse=True)
    return rows[:ROWS]


def total(history: Sequence[Sample], name: str) -> dict[str, float]:
    first, last = getattr(history[0], name), getattr(history[-1], name)
    return {"mb": last / 1024 / 1024, "since_boot_mb": (last - first) / 1024 / 1024}


def next_snapshot(now: datetime, minute: int) -> datetime:
    at = now.replace(minute=minute, second=0, microsecond=0)
    if at <= now:
        at += timedelta(hours=1)
    return at


def _run_snapshot(payload: None, *, ctx: AppContext) -> None:
    taken = sample(ctx.api.local_now())
    with ctx.plugin_state as states:
        state = cast.instance(states[orc_extras.memleak], State)
        states[orc_extras.memleak] = state._replace(history=(*state.history, taken)[-HISTORY:])


def _location(frame: tracemalloc.Frame) -> str:
    filename = frame.filename
    if any(part in filename for part in IMPORT_MACHINERY):
        return "import machinery"
    for marker in ("site-packages/", "lib/python3.14/"):
        if marker in filename:
            filename = filename.split(marker, 1)[1]
    return f"{filename}:{frame.lineno}"
