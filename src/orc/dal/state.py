"""What plugins remember over a restart: one tuple of plain values per plugin, in memory and saved to SQLite."""

import json
import sys
from collections.abc import Hashable
from datetime import UTC, datetime
from types import ModuleType
from typing import Any, override
from uuid import UUID

import orc
from orc.collections import LockedDict
from orc.dal import sqlite


class PluginState(LockedDict[ModuleType, tuple[Hashable, ...]]):
    def __init__(self) -> None:
        # a plugin that isn't in the config any more keeps its row but isn't loaded
        super().__init__({sys.modules[name]: _loads(text) for name, text in sqlite.fetch_plugin_state() if name in sys.modules})

    @override
    def pop(self, key: ModuleType, default: tuple[Hashable, ...] | None = None) -> tuple[Hashable, ...] | None:
        with self._lock:
            sqlite.delete_plugin_state(key.__name__)
            return self._data.pop(key, default)

    @override
    def _put(self, key: ModuleType, value: tuple[Hashable, ...]) -> None:
        sqlite.store_plugin_state(key.__name__, _dumps(key, value))
        super()._put(key, value)


def _dumps(plugin: ModuleType, value: tuple[Hashable, ...]) -> str:
    try:
        if type(value) is not tuple:
            raise TypeError(f"can't save a {type(value).__name__}, only a tuple")
        return json.dumps(_encode(value))
    except TypeError as exc:
        raise TypeError(f"plugin_state[{plugin.__name__}]: {exc}") from None


def _loads(text: str) -> tuple[Hashable, ...]:
    value: tuple[Hashable, ...] = _decode(json.loads(text))
    return value


def _encode(value: Any) -> Any:
    kind = type(value)  # exact, because a NamedTuple or a StrEnum would come back as a plain tuple or str
    if value is None or kind in (bool, int, float, str):
        return value
    elif kind is tuple:
        return [_encode(item) for item in value]
    elif kind is frozenset:
        return {"frozenset": sorted((_encode(item) for item in value), key=json.dumps)}
    elif kind is datetime and value.tzinfo is not None:
        return {"datetime": value.astimezone(UTC).isoformat()}
    elif kind is UUID:
        return {"uuid": str(value)}
    raise TypeError(
        f"can't save a {kind.__name__} in it, only None, bool, int, float, str, UUID, "
        "a datetime with a timezone, and tuples and frozensets of these"
    )


def _decode(saved: Any) -> Any:
    match saved:
        case list():
            return tuple(_decode(item) for item in saved)
        case {"frozenset": items}:
            return frozenset(_decode(item) for item in items)
        case {"datetime": text}:
            return datetime.fromisoformat(text).astimezone(orc.config.settings.tz)
        case {"uuid": text}:
            return UUID(text)
        case dict():
            raise ValueError(f"plugin_state holds a value this version of orc can't read: {saved}")
    return saved
