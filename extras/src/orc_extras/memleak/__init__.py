import tracemalloc
from pathlib import Path
from typing import Any

from command_cfg import scalar
from orc_engine import cast

import orc_extras.memleak
from orc.kernel.declarations import Declaration
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext
from orc_extras.memleak import api
from orc_extras.memleak.model import Settings, State
from orc_extras.memleak.web import memleak_bp

CONFIG = "orc_extras/memleak"
GRAMMAR = """
setting <key> <value>
"""
_SERIALIZERS = {"setting": scalar(Settings, types={"threshold_kb": cast.float, "snapshot_minute": cast.int})}


def declare(config: Any) -> Declaration:
    return Declaration(setup=[setup], blueprints={"memory": memleak_bp}, scripts=[Path(__file__).parent / "static" / "memleak.js"])


def setup(ctx: AppContext) -> None:
    if not tracemalloc.is_tracing():
        tracemalloc.start()
    settings = load_plugin_config(CONFIG, ctx.config, GRAMMAR, _SERIALIZERS).setting
    ctx.plugin_state[orc_extras.memleak] = State(settings, (api.sample(ctx.api.local_now()),))
    api.schedule_cron(ctx, settings.snapshot_minute)
