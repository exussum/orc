from flask import Blueprint

example_bp = Blueprint("example", __name__)


@example_bp.route("/", methods=["GET"])
def index() -> dict:
    """`from orc.webapp import app`: the AppContext is `app().orc`."""
    raise NotImplementedError


@example_bp.route("/", methods=["POST"])
def create() -> tuple[dict, int]:
    raise NotImplementedError


@example_bp.route("/<jid>", methods=["DELETE"])
def delete(jid: str) -> tuple[dict | str, int]:
    raise NotImplementedError
