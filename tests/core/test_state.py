import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from enum import StrEnum
from threading import Thread
from typing import NamedTuple
from uuid import UUID

import pytest

import orc
from orc import decorators
from orc.dal.sqlite import init_db
from orc.dal.state import StoredDict
from orc.decorators import connection

NOON = datetime(2026, 12, 29, 12, tzinfo=UTC)


class Color(StrEnum):
    RED = "red"


class Point(NamedTuple):
    x: int


@pytest.fixture
def state():
    return StoredDict()


@pytest.mark.parametrize(
    "value",
    [None, True, 3, 0.5, "text\nline", NOON, UUID(int=7), (1, ("a", None)), frozenset({"a", "b"}), (NOON, frozenset({UUID(int=7)}))],
    ids=["none", "bool", "int", "float", "str", "datetime", "uuid", "tuple", "frozenset", "nested"],
)
def test_value_comes_back_the_same(state, value):
    state["key"] = value
    assert (StoredDict()["key"], type(StoredDict()["key"])) == (value, type(value))


def test_datetime_comes_back_in_house_timezone(state):
    state["at"] = NOON
    assert state["at"].tzinfo == orc.config.settings.tz


@pytest.mark.parametrize(
    "value",
    [[1], {1}, defaultdict(int), object(), Point(1), Color.RED, datetime(2026, 12, 29), print, (1, {"a": 1})],
    ids=["list", "set", "defaultdict", "object", "namedtuple", "enum", "naive_datetime", "function", "dict_in_tuple"],
)
def test_unsaveable_value_is_refused(state, value):
    with pytest.raises(TypeError, match="can't save"):
        state["key"] = value
    assert "key" not in state


def test_refusal_names_where_the_value_went(state):
    with pytest.raises(TypeError, match=r'plugin_state\["plugin"\]\["seen"\]\["a"\]: can\'t save a list'):
        state["plugin"] = {"seen": {"a": []}}


def test_change_in_nested_dict_is_saved(state):
    state["plugin"] = {"seen": {}}
    state["plugin"]["seen"]["a"] = 1
    assert StoredDict()["plugin"] == {"seen": {"a": 1}}


def test_read_asks_database_again(state):
    state["plugin"] = {"count": 1}
    held = state["plugin"]
    StoredDict()["plugin"]["count"] = 2
    assert held["count"] == 2


def test_module_key_is_saved_by_name(state):
    state[orc] = 1
    assert state["orc"] == 1


def test_missing_key_raises(state):
    with pytest.raises(KeyError):
        state["key"]


def test_new_dict_replaces_everything_inside(state):
    state["plugin"] = {"old": {"a": 1}, "kept": 1}
    state["plugin"] = {"kept": 2}
    assert state["plugin"] == {"kept": 2}


def test_dict_replaced_by_value_leaves_no_rows(state, jobs_db):
    state["plugin"] = {"old": {"a": 1}}
    state["plugin"] = None
    assert _row_count(jobs_db) == 1


def test_similar_key_keeps_its_entries(state):
    state["a"], state["ab"], state[1], state[12] = {"x": 1}, {"x": 2}, {"x": 3}, {"x": 4}
    del state["a"], state[1]
    assert (state["ab"], state[12]) == ({"x": 2}, {"x": 4})


def test_entries_keep_order_when_changed(state):
    state["b"], state["a"], state["c"] = 1, 2, 3
    state["b"] = 4
    assert (list(state), list(state.items())) == (["b", "a", "c"], [("b", 4), ("a", 2), ("c", 3)])


def test_pop_returns_what_was_inside(state):
    state["plugin"] = {"seen": {"b": 1, "a": 2}}
    assert state.pop("plugin") == {"seen": {"b": 1, "a": 2}}
    assert not state


def test_pop_of_missing_key(state):
    assert state.pop("key", None) is None
    with pytest.raises(KeyError):
        state.pop("key")


def test_popitem_returns_what_was_inside(state):
    state["plugin"] = {"seen": 1}
    assert state.popitem() == ("plugin", {"seen": 1})


def test_setdefault_keeps_saved_value(state):
    state["plugin"] = {"seen": 1}
    assert state.setdefault("plugin", {}) == {"seen": 1}


def test_setdefault_dict_can_be_changed(state):
    state.setdefault("plugin", {})["seen"] = 1
    assert state["plugin"] == {"seen": 1}


@pytest.mark.parametrize(("saved", "default"), [("text", {}), (None, {"a": 1}), ({"a": 1}, 0)], ids=["str", "none", "dict"])
def test_setdefault_replaces_other_shape(state, saved, default):
    state["field"] = saved
    assert state.setdefault("field", default) == default


def test_same_value_writes_nothing(file_db):
    state = StoredDict()
    state["plugin"] = {"seen": frozenset([0, 8])}
    before = file_db.stat().st_size
    state["plugin"]["seen"] = frozenset([8, 0])  # equal, but iterates in the other order
    assert file_db.stat().st_size == before


def test_state_is_shared_between_threads(file_db):
    state = StoredDict()
    state["plugin"] = {}

    def add(start: int) -> None:
        for number in range(start, start + 10):
            StoredDict()["plugin"][number] = number

    threads = [Thread(target=add, args=(start,)) for start in (0, 10, 20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(state["plugin"]) == list(range(30))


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


def _row_count(jobs_db):
    return jobs_db.execute("SELECT count(*) FROM orc_plugin_state").fetchone()[0]
