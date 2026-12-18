import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

CORE_CONFIG_DIR = Path(__file__).parent / "core"
os.environ["ORC_CONFIG_DIR"] = str(CORE_CONFIG_DIR)
os.environ["ORC_QUIET_STUBS"] = "1"

from orc_queue import api as oq  # noqa: E402

import orc  # noqa: E402
from orc import decorators  # noqa: E402
from orc import model as m  # noqa: E402
from orc.dal import audio, broker, chromecast, sqlite  # noqa: E402
from orc.dal.scheduler import Scheduler  # noqa: E402
from orc.dal.sqlite import init_db  # noqa: E402
from orc.log import ActiveThread, ActiveTrigger  # noqa: E402


def manual_coordinator(scheduler: Scheduler, ctx: m.AppContext) -> None:
    # pause_job, cancel and run read the coordinator that start() builds; tests never start the scheduler thread
    scheduler._coordinator = oq.ManualCoordinator(*scheduler.queues().values(), context=ctx)


@pytest.fixture
def attach_coordinator():
    return manual_coordinator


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
