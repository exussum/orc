from datetime import datetime, timedelta

from icalendar import Component, Event

class _Query:
    def between(self, start: datetime, stop: datetime | timedelta) -> list[Event]: ...

def of(a_calendar: Component) -> _Query: ...
