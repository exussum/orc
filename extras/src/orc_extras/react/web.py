from flask import Blueprint, abort, current_app, request
from orc_engine import cast

from orc.interfaces.web import OrcFlask
from orc_extras.react import plugins

react_bp = Blueprint("react", __name__)


@react_bp.get("/")
def rules() -> dict:
    app = cast.instance(current_app, OrcFlask)
    ctx = app.orc
    state = plugins.state_of(ctx)
    asleep, now = plugins.sleeping(ctx), ctx.api.local_now()
    return {
        "rules": [
            {
                "name": name,
                "sleeping_until": until.isoformat() if (until := asleep.get(name)) else None,
                "delayed_until": delayed.isoformat() if (delayed := plugins.delayed_until(state, name, now)) else None,
                "cooling_until": cool.isoformat() if (cool := plugins.cooling_until(ctx, name)) else None,
            }
            for name in (group.name for group in state.groups)
        ]
    }


@react_bp.get("/<path:name>/sleep")
def sleep(name: str) -> dict:
    app = cast.instance(current_app, OrcFlask)
    if request.args.get("sleeping") == "1":
        return {"sleeping_until": plugins.sleep(app.orc, _known(name)).isoformat()}
    plugins.wake(app.orc, _known(name))
    return {"sleeping_until": None}


def _known(name: str) -> str:
    app = cast.instance(current_app, OrcFlask)
    if name not in {group.name for group in plugins.state_of(app.orc).groups}:
        abort(404)
    return name
