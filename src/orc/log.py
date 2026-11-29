"""The activity log: the newest rows, each a trigger and the lines it caused."""

import contextlib
import threading
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from orc import model as m

type Notify = Callable[[str, m.Notification], None]


class _ActiveState(threading.local):
    trigger: m.Trigger = m.System("unset", log_source=m.LogSource.SYSTEM)


class ActiveTrigger:
    """Per thread. Nothing clears it between jobs; a set trigger persists until clear()."""

    DEFAULT: m.Trigger = _ActiveState.trigger
    _state = _ActiveState()

    @classmethod
    def set[T: m.Trigger](cls, trigger: T) -> T:
        cls._state.trigger = trigger
        return trigger

    @classmethod
    def get(cls) -> m.Trigger:
        return cls._state.trigger

    @classmethod
    def clear(cls) -> None:
        cls._state.trigger = cls.DEFAULT

    @classmethod
    def update(cls, **changes: Any) -> m.Trigger:
        return cls.set(replace(cls.get(), **changes))


class Message:
    BOOT: str = "Boot"
    BOOT_STEP: str = "{name} — {seconds}s"
    BOOT_TOTAL: str = "started in {seconds}s"

    SNAPSHOT_TAKEN: str = "Snapshot for `{name}` until {end:%H:%M}: 💡 {lights} · 🔊 {sounds}"
    SNAPSHOT_RESTORE: str = "Restore Snapshot"
    SNAPSHOT_RESTORED: str = "Snapshot for `{name}` restored"

    THEME_OVERRIDE_CLEARED: str = "Theme override cleared"
    THEME_OVERRIDE_SET: str = "Theme override set: `{name}` {start}..{end}"
    HOLIDAY_CHECK_FAILED: str = "Market holiday check failed for {day}, treating it as a work day: {exc}"

    LIGHT_TEST_STILL_ON: str = "Light test: still on: `{names}`"
    LIGHT_TEST_STILL_OFF: str = "Light test: still off: `{names}`"
    SOUND_TEST_TEXT: str = "Test"

    RULE_SKIPPED: str = "skipped: {detail}"
    RULE_WEATHER: str = "weather: {triggers}"
    RULE_SUPPRESSED: str = "Suppressed by snapshot: {kinds}"
    DISPATCH_FAILED: str = "Dispatch failed for `{device}`: {exc}"
    VIRTUAL_DEVICE_SKIPPED: str = "Skipped `{device}`: virtual device, nothing to dispatch"

    PRESENCE_SCAN_FAILED: str = "Presence scan failed for `{name}`: {exc}"
    PRESENCE_DETECTED: str = "Presence detected: `{name}`"
    PRESENCE_LOST: str = "Presence lost: `{name}`"
    PRESENCE_EXPIRED: str = "Presence expired: `{name}`"
    PRESENCE_CHECKED_IN: str = "Presence checked in: `{name}`"
    PRESENCE_RESCAN: str = "Presence rescan"

    TAG_KEY_UPDATED: str = "Tag key for `{name}` read from Find Hub: {key}"
    TAG_KEY_FAILED: str = "Find Hub lookup failed for `{name}`: {exc}"

    TASK_QUEUED: str = "Queued: `{id}` (until {when:%I:%M})"
    TASK_EXPIRED: str = "Expired: `{id}` was not run in time"
    TASK_CANCELLED: str = "Cancelled: `{id}`"
    BUTTON_ACTION_UNKNOWN: str = "Unknown button action: `{id}`"
    LOW_BATTERY: str = "Low battery on `{device}` ({level})"
    ROOM_SET: str = "Room: `{id}` {state}"
    DEVICE_SET: str = "`{name}` {what}"
    DEVICE_SET_VOLUME: str = "volume {level}"
    DEVICE_SET_LEVEL: str = "level {level}"

    EXTERNAL_CHANGE: str = "`{device}` {attribute}: {old} → {new}"
    CONFLICTING_ARMS: str = "`{device}` given conflicting states in one run: {states}"

    ANNOUNCE: str = "Announce: {text}"

    PUSH_TITLE: str = "[{source} {date}]"
    PUSH_FAILED: str = "Push failed for `…{endpoint}`: {exc}"
    PUSH_GREETING: str = "Notifications enabled on this device"


class Log:
    ROLLUP_WINDOW = timedelta(seconds=5)
    SIZE = 200

    def __init__(self, now: Callable[[], datetime], notify: Notify) -> None:
        self._now = now
        self._notify = notify
        self._lock = threading.Lock()
        self._rows: deque[m.LogEntry] = deque(maxlen=self.SIZE)
        self.last_action: str | None = None

    def write(
        self,
        action: str,
        *,
        notification: m.Notification | None = None,
        link: str | None = None,
    ) -> m.LogEntry:
        trigger = ActiveTrigger.get()
        now = self._now()
        with self._lock:
            line = m.LogSubEntry(now, trigger.log_source, action, notified=bool(notification), link=link)
            row = self._row_for(now)
            if row:
                row.children.append(line)
            else:
                row = m.LogEntry(trigger, line)
                self._rows.appendleft(row)
        if notification:
            self._notify(action, notification)
        return row

    def add(self, row: m.LogEntry, source: m.LogSourceEnum, action: str) -> m.LogSubEntry:
        line = m.LogSubEntry(self._now(), source, action)
        with self._lock:
            row.children.append(line)
        return line

    def rows(self) -> list[m.LogEntry]:
        with self._lock:
            return list(self._rows)

    def hold(self, row: m.LogEntry) -> None:
        with self._lock:
            row.held = True

    def release(self, row: m.LogEntry) -> None:
        with self._lock:
            row.held = False

    def attach(self, row: m.LogEntry) -> None:
        trigger = ActiveTrigger.get()
        with self._lock:
            row.trigger_ids.add(trigger.id)

    def recent_row(self, name: str) -> m.LogEntry | None:
        now = self._now()
        with self._lock:
            return next((row for row in self._rows if row.trigger.name == name and now - row.touched < self.ROLLUP_WINDOW), None)

    @contextlib.contextmanager
    def opened(self, row: m.LogEntry) -> Iterator[None]:
        was_held = row.held
        self.hold(row)
        try:
            yield
        finally:
            with self._lock:
                row.held = was_held

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()

    def _row_for(self, now: datetime) -> m.LogEntry | None:
        trigger = ActiveTrigger.get()
        return next(
            (row for row in self._rows if trigger.id in row.trigger_ids and (row.held or now - row.touched < self.ROLLUP_WINDOW)),
            None,
        )
