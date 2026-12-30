from flask import Flask, current_app
from orc_engine import cast

from orc import model as m


class OrcFlask(Flask):
    orc: m.AppContext


def app() -> OrcFlask:
    return cast.instance(current_app, OrcFlask)
