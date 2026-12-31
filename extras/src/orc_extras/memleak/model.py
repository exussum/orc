from datetime import datetime
from typing import NamedTuple


class Size(NamedTuple):
    location: str
    bytes: int


class Sample(NamedTuple):
    taken: datetime
    sizes: tuple[Size, ...]
    rss: int
    heap: int
    tracer: int


class Settings(NamedTuple):
    threshold_kb: float
    snapshot_minute: int


class State(NamedTuple):
    settings: Settings
    history: tuple[Sample, ...]
