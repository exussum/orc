from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

from orc.kernel.declarations import Declaration
from orc.model import AppContext
from orc_extras.lg_tv import plugins
from orc_extras.lg_tv.dal import sqlite, webos
from orc_extras.lg_tv.dal.interfaces import WebOsBackend
from orc_extras.lg_tv.plugins import pair_tv  # noqa: F401


class Services(NamedTuple):
    tv: WebOsBackend = webos


def setup(ctx: AppContext) -> None:
    sqlite.init_db()
    ctx.api.add_state_provider("TV", partial(plugins.tv_state, ctx, plugins.backend(ctx)))


def declare(config: Any) -> Declaration:
    return Declaration(
        controllable=["LGTV"],
        icons={"LGTV": "tv"},
        dispatch={"LGTV": plugins._dispatch},
        services=Services,
        setup=[setup],
        scripts=[Path(__file__).parent / "static" / "lg_tv.js"],
        button_labels={"Pair LG TV": "Pair {device}"},
    )
