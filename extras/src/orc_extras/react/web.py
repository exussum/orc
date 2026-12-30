from typing import TYPE_CHECKING, cast

from flask import Blueprint, abort, current_app, request

import orc_extras.react
from orc_extras.react import plugins

if TYPE_CHECKING:
    from orc.interfaces.web import OrcFlask

react_bp = Blueprint("react", __name__)
app = cast("OrcFlask", current_app)


@react_bp.get("/")
def rules() -> dict:
    ctx = app.orc
    rules = ctx.plugin_config[orc_extras.react]
    disabled, delayed = (dict(ctx.plugin_state[orc_extras.react][name].items()) for name in ("disabled", "delayed"))
    now = ctx.api.local_now()
    return {
        "rules": [
            {
                "name": name,
                "sleeping_until": until.isoformat() if (until := plugins.disabled_until(disabled, name, now)) else None,
                "delayed_until": due.isoformat() if (due := plugins.delayed_until(rules, delayed, name, now)) else None,
                "cooling_until": cool.isoformat() if (cool := plugins.cooling_until(ctx, rules, name)) else None,
            }
            for name in rules.groups
        ]
    }


@react_bp.get("/<path:name>/sleep")
def sleep(name: str) -> dict:
    if request.args.get("sleeping") == "1":
        return {"sleeping_until": plugins.sleep(app.orc, _known(name)).isoformat()}
    plugins.wake(app.orc, _known(name))
    return {"sleeping_until": None}


def _known(name: str) -> str:
    if name not in app.orc.plugin_config[orc_extras.react].groups:
        abort(404)
    return name
