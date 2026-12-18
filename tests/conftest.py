import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

HOUSE_DIR = Path(__file__).parent / "house"
os.environ["ORC_CONFIG_DIR"] = str(HOUSE_DIR)
os.environ["ORC_QUIET_STUBS"] = "1"

import orc  # noqa: E402
from orc import api, decorators  # noqa: E402
from orc import model as m  # noqa: E402
from orc.dal import audio, broker, chromecast, net, sqlite  # noqa: E402
from orc.dal.scheduler import Scheduler  # noqa: E402
from orc.dal.sqlite import init_db  # noqa: E402
from orc.kernel.declarations import Declarations  # noqa: E402
from orc.log import ActiveThread, ActiveTrigger  # noqa: E402
from tests.harness import DEVICES  # noqa: E402
from tests.helpers import manual_coordinator  # noqa: E402


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--live", default=None, metavar="CONFIG_DIR", help="run tests/live against the config in CONFIG_DIR")


orc.config.load()


@pytest.fixture(autouse=True)
def reset_process_state() -> Iterator[None]:
    _reset_process_state()
    yield
    _reset_process_state()


def _reset_process_state() -> None:
    broker.adapters.clear()
    broker.status_listeners.clear()
    ActiveTrigger.clear()
    ActiveThread.clear()
    chromecast.stub.reset()
    audio.stub.reset()
    sqlite._durations.clear()
    sqlite._pending.clear()


@pytest.fixture(autouse=True)
def no_sleep() -> Iterator[None]:
    with mock.patch.object(time, "sleep", autospec=True):
        yield


@pytest.fixture(autouse=True)
def jobs_db(monkeypatch: pytest.MonkeyPatch) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(":memory:")

    @contextmanager
    def connection() -> Iterator[sqlite3.Connection]:
        with conn:
            yield conn

    monkeypatch.setattr(decorators, "connection", connection)
    init_db()
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def harness_registry(monkeypatch: pytest.MonkeyPatch) -> m.Registry:
    decl = Declarations()
    api.declare_core(decl)
    registry = decl.build(DEVICES)
    monkeypatch.setattr(orc.config, "registry", registry)
    return registry


@pytest.fixture(autouse=True)
def reset_presence(monkeypatch: pytest.MonkeyPatch) -> net.Presence:
    presence = net.Presence()
    monkeypatch.setattr(net, "presence", presence)
    monkeypatch.setattr(api, "last_seen", presence.seen)
    return presence


@pytest.fixture(autouse=True)
def ctx() -> m.AppContext:
    app = m.AppContext(Scheduler(":memory:", orc.config.settings.tz), api.runtime())
    manual_coordinator(app.scheduler, app)
    api.set_ctx(app)
    return app
