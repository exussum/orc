import sqlite3
from datetime import datetime
from typing import NamedTuple

from orc.plugins import connected


class Labelled(NamedTuple):
    label: str
    at: datetime
    rejected: bool


# Write-through cache, one dict of rows per account; only the gmail cron writes the table.
_cache: dict[str, dict[str, Labelled]] = {}


@connected
def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS orc_gmail_sorter ("
        "address TEXT NOT NULL, msgid TEXT NOT NULL, label TEXT NOT NULL, labelled_at TEXT NOT NULL, "
        "rejected INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (address, msgid))"
    )
    _cache.clear()


@connected
def _load(conn: sqlite3.Connection, address: str) -> dict[str, Labelled]:
    rows = conn.execute("SELECT msgid, label, labelled_at, rejected FROM orc_gmail_sorter WHERE address = ?", (address,))
    return {msgid: Labelled(label, datetime.fromisoformat(at), rejected == 1) for msgid, label, at, rejected in rows}


@connected
def _write(conn: sqlite3.Connection, upserts: list[tuple[str, str, str, str, int]], deletes: list[tuple[str, str]]) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO orc_gmail_sorter (address, msgid, label, labelled_at, rejected) VALUES (?, ?, ?, ?, ?)", upserts
    )
    conn.executemany("DELETE FROM orc_gmail_sorter WHERE address = ? AND msgid = ?", deletes)


def fetch_labelled(address: str) -> dict[str, Labelled]:
    if address not in _cache:
        _cache[address] = _load(address)
    return dict(_cache[address])


def store(address: str, rows: dict[str, Labelled]) -> None:
    old = fetch_labelled(address)
    upserts = [
        (address, msgid, row.label, row.at.isoformat(), 1 if row.rejected else 0) for msgid, row in rows.items() if old.get(msgid) != row
    ]
    deletes = [(address, msgid) for msgid in old.keys() - rows.keys()]
    if upserts or deletes:
        _write(upserts, deletes)
    _cache[address] = dict(rows)
