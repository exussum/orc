from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Protocol


class IcalText(Protocol):
    def to_ical(self) -> bytes: ...


class Meeting(Protocol):
    """The parts of an icalendar Event that are read. Its start and end are always datetimes: all-day events are left out."""

    uid: IcalText
    summary: IcalText | None
    start: datetime
    end: datetime

    def get(self, key: str, default: str) -> object: ...


class FeedService(Protocol):
    def fetch_ical(self, start: datetime, end: datetime | timedelta, url: str, timeout: int) -> Iterator[Meeting]: ...
