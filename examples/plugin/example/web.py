from flask import Blueprint

from orc.model import AppContext

example_bp = Blueprint("example", __name__)


@example_bp.route("/", methods=["GET"])
def index(*, ctx: AppContext) -> dict:
    raise NotImplementedError


@example_bp.route("/", methods=["POST"])
def create(*, ctx: AppContext) -> tuple[dict, int]:
    raise NotImplementedError


@example_bp.route("/<jid>", methods=["DELETE"])
def delete(jid: str, *, ctx: AppContext) -> tuple[dict | str, int]:
    raise NotImplementedError
