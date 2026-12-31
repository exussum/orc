from flask import Blueprint, abort, request

import orc_extras.react
from orc.interfaces.web import context
from orc.plugins import state_of
from orc_extras.react import plugins
from orc_extras.react.model import State

react_bp = Blueprint("react", __name__)


@react_bp.get("/")
def rules() -> dict:
    ctx = context()
    state = state_of(ctx, orc_extras.react, State)
    asleep, now = plugins.sleeping(ctx), ctx.api.local_now()
    return {
        "rules": [
            {
                "name": name,
                "sleeping_until": until.isoformat() if (until := asleep.get(name)) else None,
                "delayed_until": delayed.isoformat() if (delayed := plugins.delayed_until(state, name, now)) else None,
                "cooling_until": cool.isoformat() if (cool := plugins.cooling_until(ctx, name)) else None,
            }
            for name in (rule.name for rule in state.rules)
        ]
    }


@react_bp.get("/<path:name>/sleep")
def sleep(name: str) -> dict:
    if request.args.get("sleeping") == "1":
        return {"sleeping_until": plugins.sleep(context(), _known(name)).isoformat()}
    plugins.wake(context(), _known(name))
    return {"sleeping_until": None}


def _known(name: str) -> str:
    if name not in {rule.name for rule in state_of(context(), orc_extras.react, State).rules}:
        abort(404)
    return name
