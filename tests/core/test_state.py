import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from threading import Thread
from typing import NamedTuple
from uuid import UUID

import example
import pytest

import orc
from orc import decorators
from orc.dal.sqlite import init_db
from orc.dal.state import PluginState
from orc.decorators import connection

NOON = datetime(2026, 12, 29, 12, tzinfo=UTC)


class Color(StrEnum):
    RED = "red"


class Point(NamedTuple):
    x: int


@pytest.fixture
def state():
    return PluginState()


@pytest.mark.parametrize(
    "value",
    [None, True, 3, 0.5, "text\nline", NOON, UUID(int=7), (1, ("a", None)), frozenset({"a", "b"}), (NOON, frozenset({UUID(int=7)}))],
    ids=["none", "bool", "int", "float", "str", "datetime", "uuid", "tuple", "frozenset", "nested"],
)
def test_value_comes_back_after_restart(state, value):
    state[example] = (value,)
    (saved,) = PluginState()[example]
    assert (saved, type(saved)) == (value, type(value))


def test_datetime_comes_back_in_house_timezone(state):
    state[example] = (NOON,)
    (saved,) = PluginState()[example]
    assert saved.tzinfo == orc.config.settings.tz


@pytest.mark.parametrize(
    "value",
    [[1], {1}, {"a": 1}, object(), Point(1), Color.RED, datetime(2026, 12, 29), print, (1, [2])],
    ids=["list", "set", "dict", "object", "namedtuple", "enum", "naive_datetime", "function", "list_in_tuple"],
)
def test_unsaveable_value_is_refused(state, value):
    with pytest.raises(TypeError, match=r"plugin_state\[example\]: can't save a"):
        state[example] = (value,)
    assert state.get(example) is None


@pytest.mark.parametrize("value", [None, "text", Point(1)], ids=["none", "str", "namedtuple"])
def test_only_a_tuple_is_accepted(state, value):
    with pytest.raises(TypeError, match="only a tuple"):
        state[example] = value


def test_missing_plugin_raises(state):
    with pytest.raises(KeyError):
        state[example]


def test_update_is_saved(state):
    state[example] = (1,)
    state.update(example, lambda saved: (*saved, 2))
    assert PluginState()[example] == (1, 2)


def test_pop_is_saved(state):
    state[example] = (1,)
    assert state.pop(example) == (1,)
    assert PluginState().get(example) is None


def test_plugin_not_in_use_keeps_its_row(jobs_db):
    jobs_db.execute("INSERT INTO orc_plugin_state VALUES ('gone_plugin', '[1]')")
    assert PluginState().copy() == {}
    assert jobs_db.execute("SELECT plugin FROM orc_plugin_state").fetchall() == [("gone_plugin",)]


def test_same_value_writes_nothing(file_db):
    state = PluginState()
    state[example] = (frozenset([0, 8]),)
    before = file_db.stat().st_size
    state[example] = (frozenset([8, 0]),)  # equal, but iterates in the other order
    assert file_db.stat().st_size == before


def test_updates_from_threads_are_all_saved(file_db):
    state = PluginState()

    def add(start: int) -> None:
        for number in range(start, start + 10):
            state.update(example, lambda saved, number=number: (*(saved or ()), number))

    threads = [Thread(target=add, args=(start,)) for start in (0, 10, 20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(PluginState()[example]) == list(range(30))


@pytest.fixture
def file_db(tmp_path, monkeypatch):
    """The write-ahead log of a database on disk, which grows with every write."""
    path = tmp_path / "jobs.db"
    monkeypatch.setattr(orc.config, "settings", orc.config.settings._replace(jobs_db=str(path)))
    monkeypatch.setattr(decorators, "connection", connection)
    init_db()
    keep_log = sqlite3.connect(path)  # the last connection to close would empty the log
    keep_log.execute("SELECT count(*) FROM orc_plugin_state").fetchone()
    yield path.with_name("jobs.db-wal")
    keep_log.close()
