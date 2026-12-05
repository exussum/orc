import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import NamedTuple

from orc.plugins import connected


class Labelled(NamedTuple):
    label: str
    at: datetime
    rejected: bool


@connected
def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS orc_gmail_sorter ("
        "address TEXT NOT NULL, msgid TEXT NOT NULL, label TEXT NOT NULL, labelled_at TEXT NOT NULL, "
        "rejected INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (address, msgid))"
    )


@connected
def fetch_labelled(conn: sqlite3.Connection, address: str) -> dict[str, Labelled]:
    rows = conn.execute("SELECT msgid, label, labelled_at, rejected FROM orc_gmail_sorter WHERE address = ?", (address,))
    return {msgid: Labelled(label, datetime.fromisoformat(at), rejected == 1) for msgid, label, at, rejected in rows}


@connected
def insert_labelled(conn: sqlite3.Connection, address: str, msgid: str, label: str, at: datetime) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO orc_gmail_sorter (address, msgid, label, labelled_at) VALUES (?, ?, ?, ?)",
        (address, msgid, label, at.isoformat()),
    )


@connected
def reject(conn: sqlite3.Connection, address: str, msgid: str) -> None:
    conn.execute("UPDATE orc_gmail_sorter SET rejected = 1 WHERE address = ? AND msgid = ?", (address, msgid))


@connected
def delete_labelled(conn: sqlite3.Connection, address: str, msgids: Iterable[str]) -> None:
    conn.executemany("DELETE FROM orc_gmail_sorter WHERE address = ? AND msgid = ?", [(address, msgid) for msgid in msgids])
