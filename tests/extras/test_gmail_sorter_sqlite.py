from datetime import UTC, datetime

import pytest
from orc_extras.gmail_sorter import sqlite
from orc_extras.gmail_sorter.sqlite import Labelled

ADDRESS = "me@gmail-sorter.test"
AT = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[tuple[str, str, str, str, int]], list[tuple[str, str]]]]:
    sqlite.init_db()
    calls: list[tuple[list[tuple[str, str, str, str, int]], list[tuple[str, str]]]] = []
    write = sqlite._write

    def counted(upserts: list[tuple[str, str, str, str, int]], deletes: list[tuple[str, str]]) -> None:
        calls.append((upserts, deletes))
        write(upserts, deletes)

    monkeypatch.setattr(sqlite, "_write", counted)
    return calls


def test_store_writes_only_changes(writes: list) -> None:
    sqlite.store(ADDRESS, {"1": Labelled("Work", AT, False), "2": Labelled("Work", AT, False)})
    sqlite.store(ADDRESS, {"1": Labelled("Work", AT, True), "3": Labelled("Bank", AT, False)})

    assert writes[1] == ([(ADDRESS, "1", "Work", AT.isoformat(), 1), (ADDRESS, "3", "Bank", AT.isoformat(), 0)], [(ADDRESS, "2")])


def test_store_reaches_cache_and_table(writes: list) -> None:
    rows = {"1": Labelled("Work", AT, True)}

    sqlite.store(ADDRESS, rows)

    assert sqlite.fetch_labelled(ADDRESS) == rows
    assert sqlite._load(ADDRESS) == rows
