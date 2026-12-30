from typing import TYPE_CHECKING, Any, cast

from flask import Blueprint, abort, current_app, request

import orc_extras.react
from orc_extras.react import plugins

if TYPE_CHECKING:
    from orc.interfaces.web import OrcFlask

react_bp = Blueprint("react", __name__)
app = cast("OrcFlask", current_app)


@react_bp.get("/")
def rules() -> dict[str, Any]:
    ctx = app.orc
    state = ctx.plugin_memory[orc_extras.react]
    asleep, now = plugins.sleeping(ctx), ctx.api.local_now()
    return {
        "rules": [
            {
                "name": name,
                "sleeping_until": until.isoformat() if (until := asleep.get(name)) else None,
                "delayed_until": delayed.isoformat() if (delayed := plugins.delayed_until(state, name, now)) else None,
                "cooling_until": cool.isoformat() if (cool := plugins.cooling_until(ctx, state, name)) else None,
            }
            for name in state.groups
        ]
    }


@react_bp.get("/<path:name>/sleep")
def sleep(name: str) -> dict[str, str | None]:
    if request.args.get("sleeping") == "1":
        return {"sleeping_until": plugins.sleep(app.orc, _known(name)).isoformat()}
    plugins.wake(app.orc, _known(name))
    return {"sleeping_until": None}


def _known(name: str) -> str:
    if name not in app.orc.plugin_memory[orc_extras.react].groups:
        abort(404)
    return name
