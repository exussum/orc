from typing import TYPE_CHECKING, cast

from flask import Blueprint, current_app

if TYPE_CHECKING:
    from orc.interfaces.web import OrcFlask

example_bp = Blueprint("example", __name__)
app = cast("OrcFlask", current_app)


@example_bp.get("/")
def index() -> dict[str, object]:
    raise NotImplementedError


@example_bp.post("/")
def create() -> tuple[dict[str, object], int]:
    raise NotImplementedError


@example_bp.delete("/<jid>")
def delete(jid: str) -> tuple[dict[str, str] | str, int]:
    raise NotImplementedError
