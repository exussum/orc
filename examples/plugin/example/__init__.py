from pathlib import Path
from typing import NamedTuple

import example
from example import plugins
from example.dal import sqlite
from example.dal.bar import globex
from example.dal.foo import acme
from example.dal.interfaces import BarService, FooService
from example.model import Config, Settings, Widget, Zone
from example.web import example_bp
from orc.kernel.declarations import Declaration
from orc.kernel.grammar import Kind, array, group, integer, scalar
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext, PluginConfigs

CONFIG = "example"
GRAMMAR = """
setting <key> <value>
widget <name> <value>
zone <group> <name> <value>
"""


_SERIALIZERS: dict[str, Kind] = {
    "setting": scalar(Settings, types={"window_hours": integer, "http_timeout": integer}),
    "widget": array(Widget, types={"value": int}),
    "zone": group(Zone),
}


class Services(NamedTuple):
    foo: FooService = acme
    bar: BarService = globex


def declare(config: PluginConfigs) -> Declaration:
    s: Settings = load_plugin_config(CONFIG, config, GRAMMAR, _SERIALIZERS).setting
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
    sqlite.init_db()
    settings: Settings = cfg.setting
    widgets: list[Widget] = cfg.widget
    zones: dict[str, list[Zone]] = cfg.zone
    ctx.plugin_memory[example] = Config(settings, widgets, [z for zs in zones.values() for z in zs])
