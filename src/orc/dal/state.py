"""Plugin state: a dict kept in SQLite.

Reading asks the database every time and assigning writes to it, so there is no copy in memory. A dict stored in one
is rows of its own and comes back as another `StoredDict`, so changing it reaches the database too. Everything else
is a single value that can't be changed in place, which is why lists and sets are refused.
"""

import json
from collections.abc import ItemsView, Iterator, MutableMapping, ValuesView
from datetime import UTC, datetime
from types import ModuleType
from typing import Any, override
from uuid import UUID

import orc
from orc.dal import sqlite

_KEY_END = "\n"  # JSON escapes newlines, so none is ever inside a key
_MISSING = object()


class StoredDict(MutableMapping[Any, Any]):
    def __init__(self, path: str = "") -> None:
        self._path = path

    @override
    def __getitem__(self, key: Any) -> Any:
        if (row := sqlite.fetch_state(self._path, _key(key))) is None:
            raise KeyError(key)
        return self._load(_key(key), *row)

    @override
    def __setitem__(self, key: Any, value: Any) -> None:
        sqlite.store_state(_rows(self._path, _key(key), value))

    @override
    def __delitem__(self, key: Any) -> None:
        self.pop(key)

    @override
    def __iter__(self) -> Iterator[Any]:
        return iter([_loads(key) for key in sqlite.fetch_state_keys(self._path)])

    @override
    def __len__(self) -> int:
        return len(sqlite.fetch_state_keys(self._path))

    @override
    def items(self) -> ItemsView[Any, Any]:
        return self._entries().items()

    @override
    def values(self) -> ValuesView[Any]:
        return self._entries().values()

    @override
    def pop(self, key: Any, default: Any = _MISSING) -> Any:
        if rows := sqlite.delete_state(self._path, _key(key)):
            return _plain(rows, self._path, _key(key))
        elif default is _MISSING:
            raise KeyError(key)
        return default

    @override
    def popitem(self) -> tuple[Any, Any]:
        for key in self:
            return key, self.pop(key)
        raise KeyError("popitem(): dictionary is empty")

    @override
    def setdefault(self, key: Any, default: Any = None, /) -> Any:
        """Also replaces what is saved if only one of it and `default` is a dict: an older plugin kept something else there."""
        sqlite.store_state_default(_rows(self._path, _key(key), default))
        return self[key]

    def _entries(self) -> dict[Any, Any]:
        return {_loads(key): self._load(key, value) for key, value in sqlite.fetch_state_items(self._path)}

    def _load(self, key: str, value: str | None) -> Any:
        return StoredDict(_inside(self._path, key)) if value is None else _loads(value)


def _key(key: Any) -> str:
    return _dumps(key.__name__ if isinstance(key, ModuleType) else key)


def _inside(path: str, key: str) -> str:
    return path + key + _KEY_END


def _rows(path: str, key: str, value: Any) -> list[sqlite.StateRow]:
    if type(value) in (dict, StoredDict):  # exact here too: a defaultdict would come back without its default
        inside = _inside(path, key)
        return [(path, key, None), *(row for k, v in value.items() for row in _rows(inside, _key(k), v))]
    try:
        return [(path, key, _dumps(value))]
    except TypeError as exc:
        where = "".join(f"[{name}]" for name in _inside(path, key).splitlines())
        raise TypeError(f"plugin_state{where}: {exc}") from None


def _plain(rows: list[sqlite.StateRow], path: str, key: str) -> Any:
    (value,) = (value for at, name, value in rows if (at, name) == (path, key))
    if value is not None:
        return _loads(value)
    inside = _inside(path, key)
    return {_loads(name): _plain(rows, inside, name) for at, name, _ in rows if at == inside}


def _dumps(value: Any) -> str:
    return json.dumps(_encode(value))


def _loads(text: str) -> Any:
    return _decode(json.loads(text))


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
        f"can't save a {kind.__name__}, only None, bool, int, float, str, tuple, frozenset, UUID, "
        "a datetime with a timezone, and dicts of these"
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
