from pathlib import Path
from typing import Any, NamedTuple

from command_cfg import array, group, scalar
from orc_engine import cast

import example
from example import plugins
from example.dal import sqlite
from example.dal.bar import globex
from example.dal.foo import acme
from example.dal.interfaces import BarService, FooService
from example.model import Runtime, Settings, Widget, Zone
from example.web import example_bp
from orc.kernel.declarations import Declaration
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext

CONFIG = "example"
GRAMMAR = """
setting <key> <value>
widget <name> <value>
zone <group> <name> <value>
"""


_SERIALIZERS = {
    "setting": scalar(Settings, types={"window_hours": cast.int, "http_timeout": cast.int}),
    "widget": array(Widget, types={"value": int}),
    "zone": group(Zone),
}


class Services(NamedTuple):
    foo: FooService = acme
    bar: BarService = globex


def declare(config: Any) -> Declaration:
    s = load_plugin_config(CONFIG, config, GRAMMAR, _SERIALIZERS).setting
    return Declaration(
        controllable=["Example"],
        icons={"Example": "beaker"},
        dispatch={"Example": plugins._dispatch},
        state_providers={"Example Status": plugins.status},
        services=Services,
        setup=[setup],
        scripts=[Path(__file__).parent / "static" / "example.js"],
        button_labels={"Example Action": "Run {device}"},
        blueprints={"things": example_bp},
        secrets={s.foo_secret: str, s.bar_secret: str},
    )


def setup(ctx: AppContext) -> None:
    cfg = load_plugin_config(CONFIG, ctx.config, GRAMMAR, _SERIALIZERS)
    s = cfg.setting
    services = ctx.config.services_for(Services)
    runtime = Runtime(
        foo=services.foo,
        bar=services.bar,
        settings=s,
        widgets=cfg.widget,
        zones=[z for zs in cfg.zone.values() for z in zs],
        foo_key=ctx.config.secrets.other[s.foo_secret],
        bar_key=ctx.config.secrets.other[s.bar_secret],
    )
    sqlite.init_db()
    ctx.plugin_state[example] = runtime
