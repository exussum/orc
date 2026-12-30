from flask import Blueprint, abort, request

from orc import model as m
from orc_extras.react import plugins

react_bp = Blueprint("react", __name__)


@react_bp.get("/")
def rules(*, ctx: m.AppContext) -> dict:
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
def sleep(name: str, *, ctx: m.AppContext) -> dict:
    if request.args.get("sleeping") == "1":
        return {"sleeping_until": plugins.sleep(ctx, _known(ctx, name)).isoformat()}
    plugins.wake(ctx, _known(ctx, name))
    return {"sleeping_until": None}


def _known(ctx: m.AppContext, name: str) -> str:
    if name not in {group.name for group in plugins.state_of(ctx).groups}:
        abort(404)
    return name
