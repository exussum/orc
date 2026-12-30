from typing import TYPE_CHECKING

from flask import Flask, current_app

from orc import model as m


class OrcFlask(Flask):
    orc: m.AppContext


if TYPE_CHECKING:
    app: OrcFlask
else:
    app = current_app
