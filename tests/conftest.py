import os
import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

import pytest

os.environ["ORC_CONFIG_DIR"] = "tests/core"
os.environ["ORC_QUIET_STUBS"] = "1"

import orc  # noqa: E402
from orc import model as m  # noqa: E402

orc.config.load(m.Secrets(), {})


def pytest_addoption(parser):
    parser.addoption("--live", metavar="CONFIG_DIR", help="run tests/live against the real devices in the house config at CONFIG_DIR")


def _reset_process_state():
    from orc import log
    from orc.dal import broker
    from orc.dal.audio import stub as audio_stub
    from orc.dal.chromecast import stub as chromecast_stub

    broker.adapters.clear()
    broker.status_listeners.clear()
    log.ActiveTrigger.clear()
    log.ActiveThread.clear()
    chromecast_stub.reset()
    audio_stub.reset()


@pytest.fixture(autouse=True)
def reset_process_state():
    """Clear the process-wide state a test can leave behind (broker, active trigger, stub devices), before and after it."""
    _reset_process_state()
    yield
    _reset_process_state()


@pytest.fixture(autouse=True)
def no_sleep():
    with patch("time.sleep"):
        yield


@pytest.fixture(autouse=True)
def jobs_db(monkeypatch):
    from orc import decorators
    from orc.dal import sqlite as orc_sqlite

    conn = sqlite3.connect(":memory:")

    @contextmanager
    def connection():
        yield conn

    monkeypatch.setattr(decorators, "connection", connection)
    orc_sqlite.init_db()
    yield conn
    conn.close()
