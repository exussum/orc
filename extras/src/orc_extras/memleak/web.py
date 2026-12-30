from typing import Any

from flask import Blueprint
from orc_engine import cast

import orc_extras.memleak
from orc.interfaces.web import context
from orc_extras.memleak import api
from orc_extras.memleak.model import State

memleak_bp = Blueprint("memleak", __name__)


@memleak_bp.get("/")
def memory() -> dict[str, Any]:
    now = context().api.local_now()
    state = cast.instance(context().plugin_state[orc_extras.memleak], State)
    history = state.history
    return {
        "since": history[0].taken.isoformat(),
        "samples": len(history),
        "threshold_kb": state.settings.threshold_kb,
        "next_snapshot": api.next_snapshot(now, state.settings.snapshot_minute).isoformat(),
        "totals": {name: api.total(history, name) for name in ("rss", "heap", "tracer")},
        "rows": [row._asdict() for row in api.rank(history, state.settings.threshold_kb)],
    }
