import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from unittest import mock

import pytest

from tests.harness import HOUSE

os.environ["ORC_CONFIG_DIR"] = str(HOUSE)
os.environ["ORC_QUIET_STUBS"] = "1"

import orc  # noqa: E402
from orc import api, decorators  # noqa: E402
from orc import model as m  # noqa: E402
from orc.collections import LockedDict  # noqa: E402
from orc.dal import audio, broker, chromecast, net, sqlite, weather  # noqa: E402
from orc.dal.hub import hubitat  # noqa: E402
from orc.dal.scheduler import Scheduler  # noqa: E402
from orc.dal.sqlite import init_db  # noqa: E402
from orc.kernel.declarations import build_registry  # noqa: E402
from orc.log import ActiveThread, ActiveTrigger  # noqa: E402
from tests.harness import DEVICES, SCENARIOS, manual_coordinator, scenario_simulator  # noqa: E402

orc.config.load()
with scenario_simulator(SCENARIOS):
    pass  # the first start is the slowest, so it happens here, where no test's time limit is running


_SECONDS = {
    "tests/core/test_dal.py::TestKeepass": 2,
    "tests/extras/test_gmail_sorter_api.py": 8,  # the first to train loads sklearn
    "tests/live": 0,  # no limit: real devices take as long as they take
}


def pytest_xdist_auto_num_workers() -> int:
    return os.process_cpu_count() - 2  # with every core busy, tests run past their time limit


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        for where, seconds in _SECONDS.items():
            if item.nodeid.startswith(where):
                item.add_marker(pytest.mark.timeout(seconds))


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
    broker.stub.reset()
    weather.stub.reset()
    sqlite._durations.clear()
    sqlite._pending.clear()


@pytest.fixture(autouse=True)
def fresh_hubitat(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("_devices", "_command_sent", "_commanded"):
        monkeypatch.setattr(hubitat, name, LockedDict())
    monkeypatch.setattr(hubitat, "hub_id", None)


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
    registry = build_registry({"orc.api": api.declare_core()}, DEVICES)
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
