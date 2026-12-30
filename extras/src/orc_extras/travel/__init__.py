from pathlib import Path
from typing import NamedTuple

import orc_extras.travel
from orc.kernel.declarations import Declaration
from orc.kernel.grammar import Kind, array, integer, scalar
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext, Lane, PluginConfigs
from orc_extras.travel import plugins
from orc_extras.travel.dal import sqlite
from orc_extras.travel.dal.drive import tomtom
from orc_extras.travel.dal.flight import aerodatabox
from orc_extras.travel.dal.interfaces import DriveService, FlightService
from orc_extras.travel.model import Config, Extra, Place, Settings
from orc_extras.travel.web import travel_bp

CONFIG = "orc_extras/travel"
GRAMMAR = """
setting <key> <value>
place <name> <address>
extra <name> <minutes>
"""


_SERIALIZERS: dict[str, Kind] = {
    "setting": scalar(Settings, types={"http_timeout": integer, "buffer_minutes": integer}),
    "place": array(Place),
    "extra": array(Extra, types={"minutes": int}),
}


class Services(NamedTuple):
    drive: DriveService = tomtom
    flight: FlightService = aerodatabox


def declare(config: PluginConfigs) -> Declaration:
    s: Settings = load_plugin_config(CONFIG, config, GRAMMAR, _SERIALIZERS).setting
    return Declaration(
        services=Services,
        setup=[setup],
        blueprints={"jobs": travel_bp},
        scripts=[Path(__file__).parent / "static" / "travel.js"],
        secrets={s.tomtom_secret: str, s.aerodatabox_secret: str},
    )


def setup(ctx: AppContext) -> None:
    ctx.scheduler.queue(plugins.QUEUE, lane=Lane.BACKGROUND, persist=True)
    cfg = load_plugin_config(CONFIG, ctx.config, GRAMMAR, _SERIALIZERS)
    sqlite.init_db()
    settings: Settings = cfg.setting
    extras: list[Extra] = cfg.extra
    places: list[Place] = cfg.place
    ctx.plugin_memory[orc_extras.travel] = Config(settings, extras, places)
