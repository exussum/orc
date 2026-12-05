import pytest
from orc_extras.gmail_sorter import sqlite

ADDRESS = "me@gmail-sorter.test"

type Writes = list[tuple[list[tuple[str, str, str]], list[tuple[str, str]]]]


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> Writes:
    sqlite.init_db()
    calls: Writes = []
    write = sqlite._write

    def counted(upserts: list[tuple[str, str, str]], deletes: list[tuple[str, str]]) -> None:
        calls.append((upserts, deletes))
        write(upserts, deletes)

    monkeypatch.setattr(sqlite, "_write", counted)
    return calls


def test_store_writes_only_changes(writes: Writes) -> None:
    sqlite.store(ADDRESS, {"1": "Work", "2": "Work", "4": "Work"}, {"1": "Bank", "3": "Bank", "4": "Work"})
    sqlite.store(ADDRESS, {"1": "Bank"}, {"1": "Bank"})

    assert writes == [([(ADDRESS, "1", "Bank"), (ADDRESS, "3", "Bank")], [(ADDRESS, "2")])]


def test_store_reaches_table(writes: Writes) -> None:
    sqlite.store(ADDRESS, {}, {"1": "Work"})

    assert sqlite.fetch_labelled(ADDRESS) == {"1": "Work"}
