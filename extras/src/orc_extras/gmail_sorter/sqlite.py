import sqlite3
from collections.abc import Iterable

from orc.plugins import connected


@connected
def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS orc_gmail_sorter ("
        "address TEXT NOT NULL, msgid TEXT NOT NULL, label TEXT NOT NULL, PRIMARY KEY (address, msgid))"
    )


@connected
def _write(conn: sqlite3.Connection, upserts: list[tuple[str, str, str]], deletes: list[tuple[str, str]]) -> None:
    conn.executemany("INSERT OR REPLACE INTO orc_gmail_sorter (address, msgid, label) VALUES (?, ?, ?)", upserts)
    conn.executemany("DELETE FROM orc_gmail_sorter WHERE address = ? AND msgid = ?", deletes)


@connected
def fetch_labelled(conn: sqlite3.Connection, address: str) -> dict[str, str]:
    rows: Iterable[tuple[str, str]] = conn.execute("SELECT msgid, label FROM orc_gmail_sorter WHERE address = ?", (address,))
    return dict(rows)


def store(address: str, old: dict[str, str], new: dict[str, str]) -> None:
    # Only changed rows are written: every write lands on the Pi's SD card.
    upserts = [(address, msgid, label) for msgid, label in new.items() if old.get(msgid) != label]
    deletes = [(address, msgid) for msgid in old.keys() - new.keys()]
    if upserts or deletes:
        _write(upserts, deletes)
