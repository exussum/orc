import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache, wraps
from typing import Concatenate, Protocol, cast

import orc

audio_lock = threading.Lock()


class Cached[**P, R](Protocol):
    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> R: ...
    def cache_clear(self) -> None: ...


def cached[**P, R](fn: Callable[P, R]) -> Cached[P, R]:
    """functools.cache that keeps the function's own signature, which the standard one drops."""
    return cast("Cached[P, R]", lru_cache(maxsize=None)(fn))


def cached_last[**P, R](size: int) -> Callable[[Callable[P, R]], Cached[P, R]]:
    def decorate(fn: Callable[P, R]) -> Cached[P, R]:
        return cast("Cached[P, R]", lru_cache(maxsize=size)(fn))

    return decorate


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(orc.config.settings.jobs_db)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def connected[**P, R](fn: Callable[Concatenate[sqlite3.Connection, P], R]) -> Callable[P, R]:
    @wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        with connection() as conn:
            return fn(conn, *args, **kwargs)

    return wrapper
