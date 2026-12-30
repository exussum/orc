import sqlite3
from collections.abc import Iterable
from datetime import date, datetime

from orc import model as m
from orc.decorators import connected

_ALPHA: float = 0.3
_CLOCK_MOVED_SECONDS = 512
_DURATION_BATCH = 50

_SCHEMA = (
    "PRAGMA journal_mode=WAL",
    "CREATE TABLE IF NOT EXISTS orc_theme_override "
    "(id INTEGER PRIMARY KEY CHECK (id = 0), name TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS orc_durations (name TEXT PRIMARY KEY, samples INTEGER NOT NULL, avg REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS orc_ble_tags "
    "(person TEXT PRIMARY KEY, eik BLOB NOT NULL, anchor INTEGER NOT NULL, offset INTEGER, heard INTEGER)",
    "CREATE TABLE IF NOT EXISTS orc_push_subscriptions (endpoint TEXT PRIMARY KEY, public_key TEXT NOT NULL, auth_secret TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS orc_media (name TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, created TEXT NOT NULL)",
    # one row per entry of a StoredDict; a null value is a nested dict, whose entries have its path and key as their path
    "CREATE TABLE IF NOT EXISTS orc_plugin_state "
    "(id INTEGER PRIMARY KEY, path TEXT NOT NULL, key TEXT NOT NULL, value TEXT, UNIQUE (path, key))",
)
_DELETE_MEDIA = "DELETE FROM orc_media WHERE name = ?"
_DELETE_PUSH = "DELETE FROM orc_push_subscriptions WHERE endpoint = ?"
_DELETE_OVERRIDE = "DELETE FROM orc_theme_override WHERE id = 0"
_DELETE_STATE = "DELETE FROM orc_plugin_state WHERE (path = ? AND key = ?) OR (path >= ? AND path < ?) RETURNING id, path, key, value"
_DELETE_STATE_INSIDE = "DELETE FROM orc_plugin_state WHERE path >= ? AND path < ?"
_SELECT_MEDIA = "SELECT name, kind, title, created FROM orc_media WHERE name = ?"
_SELECT_MEDIA_NAMES = "SELECT name FROM orc_media"
_SELECT_PUSH = "SELECT endpoint, public_key, auth_secret FROM orc_push_subscriptions"
_SELECT_STATE = "SELECT value FROM orc_plugin_state WHERE path = ? AND key = ?"
_SELECT_STATE_ITEMS = "SELECT key, value FROM orc_plugin_state WHERE path = ? ORDER BY id"
_SELECT_STATE_KEYS = "SELECT key FROM orc_plugin_state WHERE path = ? ORDER BY id"
_SELECT_TAGS = "SELECT person, eik, anchor, offset, heard FROM orc_ble_tags"
_SELECT_OVERRIDE = "SELECT name, start, end FROM orc_theme_override WHERE id = 0"
_SELECT_DURATIONS = "SELECT name, samples, avg FROM orc_durations ORDER BY name"
_UPSERT_MEDIA = (
    "INSERT INTO orc_media (name, kind, title, created) VALUES (?, ?, ?, ?) "
    "ON CONFLICT(name) DO UPDATE SET kind = excluded.kind, title = excluded.title, created = excluded.created"
)
_UPSERT_PUSH = (
    "INSERT INTO orc_push_subscriptions (endpoint, public_key, auth_secret) VALUES (?, ?, ?) "
    "ON CONFLICT(endpoint) DO UPDATE SET public_key=excluded.public_key, auth_secret=excluded.auth_secret"
)
_UPSERT_OVERRIDE = (
    "INSERT INTO orc_theme_override (id, name, start, end) VALUES (0, ?, ?, ?) "
    "ON CONFLICT(id) DO UPDATE SET name=excluded.name, start=excluded.start, end=excluded.end"
)
_UPSERT_STATE = (
    "INSERT INTO orc_plugin_state (path, key, value) VALUES (?, ?, ?) ON CONFLICT(path, key) DO UPDATE SET value = excluded.value"
)
_UPDATE_CLOCK = "UPDATE orc_ble_tags SET offset = ?, heard = ? WHERE person = ? AND (offset IS NULL OR abs(? - offset) > ?)"
_UPSERT_TAG_KEY = (
    "INSERT INTO orc_ble_tags (person, eik, anchor) VALUES (?, ?, ?) "
    "ON CONFLICT(person) DO UPDATE SET eik = excluded.eik, anchor = excluded.anchor, offset = NULL, heard = NULL"
)
_UPSERT_DURATION = (
    "INSERT INTO orc_durations (name, samples, avg) VALUES (?, ?, ?) "
    "ON CONFLICT(name) DO UPDATE SET samples = excluded.samples, avg = excluded.avg"
)

type StateRow = tuple[str, str, str | None]  # path, key, value

_durations: dict[str, tuple[int, float]] = {}
_pending: list[str] = []


@connected
def delete_media(conn: sqlite3.Connection, names: Iterable[str]) -> None:
    conn.executemany(_DELETE_MEDIA, [(name,) for name in names])


@connected
def delete_push_subscription(conn: sqlite3.Connection, endpoint: str) -> None:
    conn.execute(_DELETE_PUSH, (endpoint,))


@connected
def delete_state(conn: sqlite3.Connection, path: str, key: str) -> list[StateRow]:
    """Deletes an entry and everything inside it, and returns their rows in the order they were added."""
    rows = conn.execute(_DELETE_STATE, (path, key, *_inside(path, key))).fetchall()
    return [(path, key, value) for _, path, key, value in sorted(rows)]


@connected
def delete_theme_override(conn: sqlite3.Connection) -> None:
    conn.execute(_DELETE_OVERRIDE)


@connected
def fetch_media_file(conn: sqlite3.Connection, name: str) -> m.MediaFile | None:
    if (row := conn.execute(_SELECT_MEDIA, (name,)).fetchone()) is None:
        return None
    name, kind, title, created = row
    return m.MediaFile(name, m.MediaKind(kind), title, datetime.fromisoformat(created))


@connected
def fetch_media_names(conn: sqlite3.Connection) -> set[str]:
    return {name for (name,) in conn.execute(_SELECT_MEDIA_NAMES)}


@connected
def fetch_push_subscriptions(conn: sqlite3.Connection) -> list[m.PushSubscription]:
    return [m.PushSubscription(*row) for row in conn.execute(_SELECT_PUSH)]


@connected
def fetch_state(conn: sqlite3.Connection, path: str, key: str) -> tuple[str | None] | None:
    return conn.execute(_SELECT_STATE, (path, key)).fetchone()


@connected
def fetch_state_items(conn: sqlite3.Connection, path: str) -> list[tuple[str, str | None]]:
    return conn.execute(_SELECT_STATE_ITEMS, (path,)).fetchall()


@connected
def fetch_state_keys(conn: sqlite3.Connection, path: str) -> list[str]:
    return [key for (key,) in conn.execute(_SELECT_STATE_KEYS, (path,))]


@connected
def fetch_tags(conn: sqlite3.Connection) -> list[m.Tag]:
    return [
        m.Tag(person, m.BleKey(bytes(eik), anchor), m.TagClock(offset, heard) if heard is not None else None)
        for person, eik, anchor, offset, heard in conn.execute(_SELECT_TAGS)
    ]


@connected
def fetch_theme_override(conn: sqlite3.Connection) -> tuple[str, date, date] | None:
    row = conn.execute(_SELECT_OVERRIDE).fetchone()
    if not row:
        return None
    return (row[0], date.fromisoformat(row[1]), date.fromisoformat(row[2]))


@connected
def init_db(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA:
        conn.execute(statement)


@connected
def load_durations(conn: sqlite3.Connection) -> None:
    _pending.clear()
    _durations.clear()
    _durations.update({name: (samples, avg) for name, samples, avg in conn.execute(_SELECT_DURATIONS)})


@connected
def insert_media(conn: sqlite3.Connection, file: m.MediaFile) -> None:
    conn.execute(_UPSERT_MEDIA, (file.name, file.kind, file.title, file.created.isoformat()))


@connected
def insert_push_subscription(conn: sqlite3.Connection, subscription: m.PushSubscription) -> None:
    conn.execute(_UPSERT_PUSH, subscription)


@connected
def insert_theme_override(conn: sqlite3.Connection, override: tuple[str, date, date]) -> None:
    conn.execute(_UPSERT_OVERRIDE, (override[0], override[1].isoformat(), override[2].isoformat()))


@connected
def store_state(conn: sqlite3.Connection, rows: list[StateRow]) -> None:
    """Stores an entry, the first row, and what is inside it, in place of what was there."""
    _replace_state(conn, rows)


@connected
def store_state_default(conn: sqlite3.Connection, rows: list[StateRow]) -> None:
    """Like `store_state`, but keeps an entry that is there already, unless only one of the two is a dict."""
    (path, key, value), *_ = rows
    conn.execute("BEGIN IMMEDIATE")
    found = conn.execute(_SELECT_STATE, (path, key)).fetchone()
    if found is None or (found[0] is None) != (value is None):
        _replace_state(conn, rows)


@connected
def upsert_tag_key(conn: sqlite3.Connection, person: str, key: m.BleKey) -> None:
    conn.execute(_UPSERT_TAG_KEY, (person, key.eik, key.anchor))


@connected
def update_tag_clock(conn: sqlite3.Connection, person: str, clock: m.TagClock) -> None:
    conn.execute(_UPDATE_CLOCK, (clock.offset, clock.heard, person, clock.offset, _CLOCK_MOVED_SECONDS))


def durations() -> dict[str, tuple[int, float]]:
    return dict(_durations)


def update_avg(name: str, duration: float) -> None:
    global _pending
    samples, avg = _durations.get(name, (0, duration))
    _durations[name] = (samples + 1, _ALPHA * duration + (1 - _ALPHA) * avg)
    _pending.append(name)
    if len(_pending) >= _DURATION_BATCH:
        batch, _pending = _pending, []
        _write_durations([(n, *_durations[n]) for n in set(batch)])


@connected
def _write_durations(conn: sqlite3.Connection, rows: list[tuple[str, int, float]]) -> None:
    conn.executemany(_UPSERT_DURATION, rows)


def _replace_state(conn: sqlite3.Connection, rows: list[StateRow]) -> None:
    (path, key, _), *_ = rows
    conn.execute(_DELETE_STATE_INSIDE, _inside(path, key))
    conn.executemany(_UPSERT_STATE, rows)


def _inside(path: str, key: str) -> tuple[str, str]:
    # Every path inside an entry starts with the entry's own path and key; the second bound is the next string after those
    return f"{path}{key}\n", f"{path}{key}\v"
