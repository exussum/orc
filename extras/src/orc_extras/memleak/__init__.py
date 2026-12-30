import linecache
import tracemalloc
from collections.abc import Hashable, Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import psutil
from command_cfg import scalar
from flask import Blueprint, current_app
from orc_engine import cast as engine_cast

import orc_extras.memleak
from orc.kernel.declarations import Declaration
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext

if TYPE_CHECKING:
    from orc.interfaces.web import OrcFlask

CONFIG = "orc_extras/memleak"
CRON_ID = "memleak-cron"
GRAMMAR = """
setting <key> <value>
"""
HISTORY = 48
IMPORT_MACHINERY = ("importlib", "<frozen abc>", "/abc.py", "/enum.py", "/dataclasses.py", "/re/_compiler.py", "/typing.py")
ROWS = 25

bp = Blueprint("memleak", __name__)
app = cast("OrcFlask", current_app)


class Row(NamedTuple):
    location: str
    kb: float
    kb_per_hour: float
    grown: int
    intervals: int
    since_boot_kb: float


class Sample(NamedTuple):
    taken: datetime
    sizes: tuple[tuple[str, int], ...]  # location, bytes
    rss: int
    heap: int
    tracer: int


class Settings(NamedTuple):
    threshold_kb: float
    snapshot_minute: int


class State(NamedTuple):
    settings: Settings
    history: tuple[Sample, ...]


_SERIALIZERS = {"setting": scalar(Settings, types={"threshold_kb": engine_cast.float, "snapshot_minute": engine_cast.int})}


def declare(config: Any) -> Declaration:
    return Declaration(setup=[setup], blueprints={"memory": bp}, scripts=[Path(__file__).parent / "static" / "memleak.js"])


def setup(ctx: AppContext) -> None:
    if not tracemalloc.is_tracing():
        tracemalloc.start()
    settings = load_plugin_config(CONFIG, ctx.config, GRAMMAR, _SERIALIZERS).setting
    ctx.plugin_state[orc_extras.memleak] = State(settings, (sample(ctx.api.local_now()),))
    ctx.scheduler.cron(_snapshot, f"{settings.snapshot_minute} * * * *", id=CRON_ID, name="Memory Cron")


@bp.get("/")
def memory() -> dict[str, Any]:
    now = app.orc.api.local_now()
    state = engine_cast.instance(app.orc.plugin_state[orc_extras.memleak], State)
    history = state.history
    return {
        "since": history[0].taken.isoformat(),
        "samples": len(history),
        "threshold_kb": state.settings.threshold_kb,
        "next_snapshot": _next_snapshot(now, state.settings.snapshot_minute).isoformat(),
        "totals": {name: _total(history, name) for name in ("rss", "heap", "tracer")},
        "rows": [row._asdict() for row in rank(history, state.settings.threshold_kb)],
    }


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
    return Sample(now, tuple(sizes.items()), rss, heap, tracer)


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


def _total(history: Sequence[Sample], name: str) -> dict[str, float]:
    first, last = getattr(history[0], name), getattr(history[-1], name)
    return {"mb": last / 1024 / 1024, "since_boot_mb": (last - first) / 1024 / 1024}


def _next_snapshot(now: datetime, minute: int) -> datetime:
    at = now.replace(minute=minute, second=0, microsecond=0)
    if at <= now:
        at += timedelta(hours=1)
    return at


def _snapshot(payload: None, *, ctx: AppContext) -> None:
    taken = sample(ctx.api.local_now())

    def add(old: tuple[Hashable, ...] | None) -> State:
        state = engine_cast.instance(old, State)
        return state._replace(history=(*state.history, taken)[-HISTORY:])

    ctx.plugin_state.update(orc_extras.memleak, add)


def _location(frame: tracemalloc.Frame) -> str:
    filename = frame.filename
    if any(part in filename for part in IMPORT_MACHINERY):
        return "import machinery"
    for marker in ("site-packages/", "lib/python3.14/"):
        if marker in filename:
            filename = filename.split(marker, 1)[1]
    return f"{filename}:{frame.lineno}"
