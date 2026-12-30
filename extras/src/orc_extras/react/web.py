from flask import Blueprint, abort, request

from orc.interfaces.web import context
from orc_extras.react import api

react_bp = Blueprint("react", __name__)


@react_bp.get("/")
def rules() -> dict:
    ctx = context()
    state = api.state_of(ctx)
    asleep, now = api.sleeping(ctx), ctx.api.local_now()
    return {
        "rules": [
            {
                "name": name,
                "sleeping_until": until.isoformat() if (until := asleep.get(name)) else None,
                "delayed_until": delayed.isoformat() if (delayed := api.delayed_until(state, name, now)) else None,
                "cooling_until": cool.isoformat() if (cool := api.cooling_until(ctx, name)) else None,
            }
            for name in (group.name for group in state.groups)
        ]
    }


@react_bp.get("/<path:name>/sleep")
def sleep(name: str) -> dict:
    if request.args.get("sleeping") == "1":
        return {"sleeping_until": api.sleep(context(), _known(name)).isoformat()}
    api.wake(context(), _known(name))
    return {"sleeping_until": None}


def _known(name: str) -> str:
    if name not in {group.name for group in api.state_of(context()).groups}:
        abort(404)
    return name
