"""The activity log: the newest lines, flat, each tagged with the thread it belongs to."""

import contextlib
import threading
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from orc import model as m

type Notify = Callable[[m.Text, m.Notification], None]


class _ActiveState(threading.local):
    trigger: m.Trigger = m.Trigger("unset", log_source=m.LogSource.SYSTEM)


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


class _ActiveThreadState(threading.local):
    thread: UUID | None = None


class ActiveThread:
    """The log thread lines join, per thread. Set by an edge or a run; nothing clears it between jobs."""

    _state = _ActiveThreadState()

    @classmethod
    def set(cls, thread: UUID | None) -> UUID | None:
        cls._state.thread = thread
        return thread

    @classmethod
    def get(cls) -> UUID | None:
        return cls._state.thread

    @classmethod
    def clear(cls) -> None:
        cls._state.thread = None

    @classmethod
    @contextlib.contextmanager
    def open(cls) -> Iterator[UUID]:
        previous = cls.get()
        thread = previous if previous is not None else uuid4()
        cls.set(thread)
        try:
            yield thread
        finally:
            cls.set(previous)

    @classmethod
    @contextlib.contextmanager
    def fresh(cls) -> Iterator[None]:
        previous = cls.get()
        cls.clear()
        try:
            yield
        finally:
            cls.set(previous)


@dataclass(frozen=True)
class LogContextJob:
    """A job that sets a trigger and log thread, runs fn, then clears both."""

    fn: Callable[..., Any]
    trigger: m.Trigger
    thread: UUID | None

    @property
    def __wrapped__(self) -> Callable[..., Any]:  # orc_queue reads fn's signature to inject ctx and payload
        return self.fn

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.trigger == ActiveTrigger.DEFAULT:  # an unpickled DEFAULT is a copy; on_heard compares by identity
            ActiveTrigger.clear()
        else:
            ActiveTrigger.set(self.trigger)
        ActiveThread.set(self.thread)
        try:
            return self.fn(*args, **kwargs)
        finally:
            ActiveTrigger.clear()
            ActiveThread.clear()


def continue_run(fn: Callable[..., Any]) -> LogContextJob:
    return LogContextJob(fn, ActiveTrigger.get(), ActiveThread.get())


def new_run(fn: Callable[..., Any]) -> LogContextJob:
    return LogContextJob(fn, ActiveTrigger.get(), None)


def new_run_as(fn: Callable[..., Any], trigger: m.Trigger) -> LogContextJob:
    return LogContextJob(fn, trigger, None)


class Message:
    BOOT: str = "Boot"
    BOOT_STEP: str = "{name} — {seconds}s"
    BOOT_TOTAL: str = "started in {seconds}s"

    SNAPSHOT_TAKEN: str = "Snapshot for {name!c} until {end:%H:%M}: 💡 {lights} · 🔊 {sounds}"
    SNAPSHOT_RESTORE: str = "Restore Snapshot"
    SNAPSHOT_RESTORED: str = "Snapshot for {name!c} restored"

    THEME_OVERRIDE_CLEARED: str = "Theme override cleared"
    THEME_OVERRIDE_SET: str = "Theme override set: {name!c} {start}..{end}"
    HOLIDAY_CHECK_FAILED: str = "Market holiday check failed for {day}, treating it as a work day: {exc}"

    LIGHT_TEST_STILL_ON: str = "Light test: still on: {names!c}"
    LIGHT_TEST_STILL_OFF: str = "Light test: still off: {names!c}"
    SOUND_TEST_TEXT: str = "Test"

    RULE_SKIPPED: str = "skipped: {detail}"
    RULE_WEATHER: str = "weather: {triggers}"
    RULE_SUPPRESSED: str = "Suppressed by snapshot: {kind!c}"
    DISPATCH_FAILED: str = "Dispatch failed for {device!c}: {exc}"
    VIRTUAL_DEVICE_SKIPPED: str = "Skipped {device!c}: virtual device, nothing to dispatch"

    PRESENCE_SCAN_FAILED: str = "Presence scan failed for {name!c}: {exc}"
    PRESENCE_DETECTED: str = "Presence detected: {name!c}"
    PRESENCE_LOST: str = "Presence lost: {name!c}"
    PRESENCE_EXPIRED: str = "Presence expired: {name!c}"
    PRESENCE_CHECKED_IN: str = "Presence checked in: {name!c}"
    PRESENCE_RESCAN: str = "Presence rescan"

    TAG_KEY_UPDATED: str = "Tag key for {name!c} read from Find Hub: {key}"
    TAG_KEY_FAILED: str = "Find Hub lookup failed for {name!c}: {exc}"

    TASK_QUEUED: str = "Queued: {id!c} (until {when:%I:%M})"
    TASK_EXPIRED: str = "Expired: {id!c} was not run in time"
    TASK_CANCELLED: str = "Cancelled: {id!c}"
    TASK_PAUSED: str = "Paused: {id!c} ({when:%a %I:%M %p})"
    TASK_UNPAUSED: str = "Unpaused: {id!c} ({when:%a %I:%M %p})"
    BUTTON_ACTION_UNKNOWN: str = "Unknown button action: {id!c}"
    LOW_BATTERY: str = "Low battery on {device!c} ({level})"
    ROOM_SET: str = "Room: {id!c} {state}"
    RUNNING: str = "Running {name!c}"
    DEVICE_SET: str = "{name!c} {state}"
    DEVICE_SET_VOLUME: str = "{name!c} volume {level}"
    DEVICE_SET_LEVEL: str = "{name!c} level {level}"

    EXTERNAL_CHANGE: str = "{device!c} {attribute}: {old} → {new}"
    ROLLED_UP: str = "{count} devices changed"
    CONFLICTING_ARMS: str = "{device!c} given conflicting states in one run: {states}"

    ANNOUNCE: str = "Announce: {text}"

    PUSH_FAILED: str = "Push failed for {endpoint!c}: {exc}"
    PUSH_GREETING: str = "Notifications enabled on this device"


class Log:
    SIZE = 200

    def __init__(self, now: Callable[[], datetime], notify: Notify) -> None:
        self._now = now
        self._notify = notify
        self._lock = threading.Lock()
        self._lines: deque[m.Line] = deque(maxlen=self.SIZE)
        self.last_action: m.Text | None = None

    def write(
        self,
        action: m.Text,
        *,
        notification: m.Notification | None = None,
        link: str | None = None,
        skipped: str | None = None,
    ) -> m.Line:
        trigger = ActiveTrigger.get()
        metadata: set[m.LineAttr] = set()
        if notification is not None:
            metadata.add(m.Notified())
        if link is not None:
            metadata.add(m.Link(link))
        if skipped is not None:
            metadata.add(m.Skipped(skipped))
        if isinstance(trigger, m.Broker) and trigger.log_source is m.LogSource.EXTERNAL:
            metadata.add(m.Collapse())
        line = m.Line(self._now(), action, trigger.log_source, ActiveThread.get(), frozenset(metadata))
        with self._lock:
            self._lines.appendleft(line)
        if notification is not None:
            self._notify(action, notification)
        return line

    def lines(self) -> list[m.Line]:
        with self._lock:
            return list(self._lines)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
