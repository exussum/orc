"""Scenario harness: boots orc's real loader from this directory's config.orc, routes
sensor messages through the broker's receive path, and records the light commands
that reach the adapter. Queued jobs are held until ``House.drain_job_queue()`` runs them.
"""

import hashlib
import itertools
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import time_machine

from orc import api, config, decorators
from orc import model as m
from orc.dal import broker, net, sqlite
from orc.dal.mqtt import hubitat
from orc.interfaces import inbound
from orc.interfaces.runner import _build_flask
from orc.log import ActiveTrigger
from orc.security import FMDN_SERVICE_UUID

HERE = Path(__file__).parent
# Device targets from config.orc mapped to fixed ids; a target missing here is a virtual device.
ZIGBEE = {
    "bedroom lamp": ("1", frozenset()),
    "living room desk": ("2", frozenset()),
    "entrance motion": ("16", frozenset()),
    "patio door": ("56", frozenset()),
    "front door": ("3", frozenset()),
    "scene": ("40", frozenset()),
}


def _members() -> Iterator[Any]:
    yield from config.devices.Light
    yield from config.devices.Sensor
    yield from config.devices.Button


def _device_id(name: str) -> str:
    return next(m_.value for m_ in _members() if m_.name == name)


def _device_name(device_id: str) -> str:
    return next((m_.name for m_ in _members() if m_.value == device_id), device_id)


KEY_ANCHOR = 1_700_000_000  # the tags' clock zero; any fixed second works


def _tag_key(person: str) -> m.BleKey:
    return m.BleKey(eik=hashlib.sha256(person.encode()).digest()[:16], anchor=KEY_ANCHOR)


class Recorder:
    """Stands in for a broker adapter: turns scenario messages into statuses and sends
    nothing. Commands are recorded where ``api.dispatch`` is called, not here, because
    dispatch sends a call's commands on parallel threads in no fixed order."""

    namespaces: tuple[str, ...] = ("scenario",)
    device_types: tuple[str, ...] = ("Light",)

    def __init__(self) -> None:
        self.states: dict[str, m.DeviceState] = {}

    def ac_handler(self, ctx: Any, device: m.DeviceEnum, command: Any, stream: Any) -> None:
        """Stands in for the LG AC transport: sends nothing."""

    def snapshot(self) -> tuple[m.DeviceState, ...]:
        return tuple(self.states.values())

    def encode(self, device: m.DeviceEnum, command: Any) -> tuple[()]:
        return ()

    def decode(self, topic: str, doc: dict[str, Any]) -> tuple[m.Status, ...]:
        device_id = topic.rsplit("/", 1)[-1]
        device = m.Device(device_id, _device_name(device_id), "hubitat")
        attribute, value = doc["attribute"], doc["value"]
        previous = self.states.get(device_id)
        old = previous.attributes.get(attribute) if previous else None
        attributes = {**(previous.attributes if previous else {}), attribute: value}
        self.states[device_id] = m.DeviceState(device, attributes, None)
        return (m.Status(device, attribute, old, value, hubitat.HubitatSource.HUBITAT),)


class Jobs:
    """Stands in for the Scheduler. Only ``now`` and ``once`` queue work; every other
    scheduler call is a no-op because scenarios drive the house, not the timers. Like the
    real scheduler, each job keeps the trigger that was active when it was queued."""

    def __init__(self) -> None:
        self.pending: dict[str, tuple[Any, Any, datetime | None, Any]] = {}
        self._ids = itertools.count(1)

    def now(self, func: Any, payload: Any = None, *, name: str | None = None, queue: Any = None) -> None:
        self.pending[f"job-{next(self._ids)}"] = (func, payload, None, ActiveTrigger.get())

    def once(
        self, func: Any, when: datetime, payload: Any = None, *, id: str | None = None, name: str | None = None, queue: Any = None
    ) -> None:
        self.pending[id or f"job-{next(self._ids)}"] = (func, payload, when, ActiveTrigger.get())  # a fixed id replaces the queued job

    # The rest of the Scheduler surface the app calls. Scenarios drive the house, not the timers, so these do nothing.
    def cron(self, *args: Any, **kwargs: Any) -> None: ...
    def sync(self, *args: Any, **kwargs: Any) -> None: ...
    def cancel(self, *args: Any, **kwargs: Any) -> None: ...
    def jobs(self, *args: Any, **kwargs: Any) -> None: ...
    def queues(self, *args: Any, **kwargs: Any) -> None: ...
    def pause_job(self, *args: Any, **kwargs: Any) -> None: ...
    def pause_queue(self, *args: Any, **kwargs: Any) -> None: ...
    def release_queue(self, *args: Any, **kwargs: Any) -> None: ...
    def resume(self, *args: Any, **kwargs: Any) -> None: ...
    def run_now(self, *args: Any, **kwargs: Any) -> None: ...
    def service(self, *args: Any, **kwargs: Any) -> None: ...
    def start(self, *args: Any, **kwargs: Any) -> None: ...
    def add_listener(self, *args: Any, **kwargs: Any) -> None: ...


class House:
    """The driver tests use: every action a person or the house takes, and every thing they can observe."""

    def __init__(self, ctx: m.AppContext, recorder: Recorder, jobs: Jobs, clock: Any) -> None:
        self.ctx = ctx
        self.recorder = recorder
        self.jobs = jobs
        self.clock = clock
        self.web = _build_flask(ctx).test_client()
        self.dispatched: list[tuple[tuple[str, Any], ...]] = []  # one entry per api.dispatch call
        self.probed: list[list[str]] = []  # who the BLE probe was asked about
        self.ble_answering: set[str] = set()  # tagged people the BLE probe hears
        self.lan_answering: set[str] = set()  # people the LAN scan finds
        self.ble_in_scan: tuple[str, ...] = ()  # tagged people heard while a LAN scan runs

    def report(self, device: str, attribute: str, value: Any) -> None:
        """Deliver a status for the configured device named ``device``, e.g. ``ENTRANCE_SENSOR``."""
        payload = json.dumps({"attribute": attribute, "value": value}).encode()
        broker.receive(f"scenario/{_device_id(device)}", payload)

    def _run(self, key: str) -> None:
        func, payload, _, trigger = self.jobs.pending.pop(key)
        ActiveTrigger.set(trigger)
        func(payload, ctx=self.ctx)

    def _run_earliest(self) -> None:
        """Run the queued job due first. A job with no time is due now; a delayed one at its time."""
        key = min(self.jobs.pending, key=lambda k: self.jobs.pending[k][2] or api.local_now())
        when = self.jobs.pending[key][2]
        if when is not None and when > api.local_now():
            self.clock.move_to(when)
        self._run(key)

    def run_next_job(self) -> None:
        """Run the job that is due first, only that one."""
        self._run_earliest()

    def run_ready_jobs(self) -> None:
        """Run the jobs that are due now, leaving delayed ones (the cleanup) queued."""
        while any(when is None for _, _, when, _ in self.jobs.pending.values()):
            self._run(next(k for k, (_, _, when, _) in self.jobs.pending.items() if when is None))

    def drain_job_queue(self) -> None:
        """Run queued work in time order until none is left."""
        while self.jobs.pending:
            self._run_earliest()

    def commands(self) -> list[tuple[tuple[str, Any], ...]]:
        """The commands asked for since the last call, one tuple per dispatch, each as
        (device, value) in the order the caller passed them."""
        sent, self.dispatched = self.dispatched, []
        return sent

    def _record_dispatch(self, dispatch: Any) -> Any:
        def record(commands: Any, *args: Any, **kwargs: Any) -> None:
            commands = tuple(commands)
            if commands:  # a call with nothing to send is not worth asserting on
                self.dispatched.append(tuple((device.name, command.value) for command in commands for device in command.subject.all()))
            dispatch(commands, *args, **kwargs)

        return record

    def ble_hears(self, *people: str) -> None:
        """A BLE tag broadcasts and the real listener (``Presence._seen``) takes the frame."""
        for person in people:
            self._frame_from(person)

    def _frame_from(self, person: str) -> None:
        presence = net.presence
        presence._index = net._eid_index(presence._tags, presence._clocks.copy(), presence._now())
        eid = next(eid for eid, (owner, _) in presence._index.items() if owner == person)
        frame = bytes([0x40]) + eid
        presence._seen(None, SimpleNamespace(service_data={FMDN_SERVICE_UUID: frame}))

    def rescan(self, *, ble: tuple[str, ...] = (), lan: tuple[str, ...] = ()) -> None:
        """Press the rescan button. While the scan runs the ``ble`` people are heard and the
        ``lan`` people answer."""
        self.ble_in_scan, self.lan_answering = ble, set(lan)
        assert self.web.get("/api/presence/run").status_code == 200

    def probe_answers(self, *people: str) -> None:
        """The tagged people who answer the BLE probe when the cleanup asks."""
        self.ble_answering = set(people)

    def lan_sees(self, *people: str) -> None:
        """The people the LAN answers for from now on, until changed."""
        self.lan_answering = set(people)

    def cron_scan(self, *, lan: tuple[str, ...] = (), ble: tuple[str, ...] = ()) -> None:
        """The scheduled presence check fires. The LAN answers with ``lan``; tagged people are
        probed over BLE and answer with ``ble``."""
        self.lan_answering, self.ble_answering = set(lan), set(ble)
        inbound.check_presence_cron()

    def advance(self, delta: timedelta) -> None:
        self.clock.move_to(api.local_now() + delta)

    def at(self, when: datetime) -> None:
        """Set the house clock to ``when``."""
        self.clock.move_to(when)

    def probe(self, names: Any) -> None:
        """Stands in for the BLE probe, which otherwise waits out its full timeout: the tags that
        answer send frames through the real listener, then the answers are marked as the probe does."""
        if names:  # the real probe returns at once for nobody, so that is not a probe
            self.probed.append(sorted(names))
        answering = sorted(set(names) & self.ble_answering)
        start = net.presence._now()
        for person in answering:
            self._frame_from(person)
        net.presence.mark(answering, start)

    def lan_scan(self, people: Any) -> tuple[set[str], list[Any]]:
        """Stands in for the LAN sniff, which needs the real network."""
        self.ble_hears(*self.ble_in_scan)
        return set(self.lan_answering), []

    def checkin(self, person: str) -> None:
        """Press the check-in button for ``person``."""
        assert self.web.get(f"/api/presence/{person}/checkin").status_code == 200

    def expire(self, person: str) -> None:
        """Press the expire button for ``person``."""
        assert self.web.get(f"/api/presence/{person}/expire").status_code == 200

    def present(self) -> set[str]:
        return api.present_names()

    def log_rows(self) -> list[tuple[str, str, list[str]]]:
        """Each activity-log row as (source, head line, child lines), newest row first."""
        return [(row.trigger.log_source.value, row.head.action, [line.action for line in row.children]) for row in self.ctx.log.rows()]

    def activity(self) -> list[str]:
        """Every line in the activity log, newest row first, as its text."""
        return [line.action for row in self.ctx.log.rows() for line in (row.head, *row.children)]


@pytest.fixture
def jobs_db(monkeypatch):
    conn = sqlite3.connect(":memory:")

    @contextmanager
    def connection():
        yield conn

    monkeypatch.setattr(decorators, "connection", connection)
    monkeypatch.setattr(sqlite, "connection", connection)
    sqlite.init_db()
    yield conn
    conn.close()


@pytest.fixture
def house(monkeypatch, jobs_db):
    saved = dict(vars(config))  # config is a process-wide singleton; put it back afterwards
    traveller = None
    try:
        monkeypatch.setenv("ORC_CONFIG_DIR", str(HERE))
        config.load(m.Secrets(), ZIGBEE)
        net.presence.__init__()  # BLE presence is process-wide state; start each scenario empty
        net.presence.start(config.tags, config.settings.tz, inbound.on_heard)
        for tag in config.tags:
            net.presence.set_key(tag.person, _tag_key(tag.person))

        jobs = Jobs()
        ctx = m.AppContext(jobs, api.runtime())
        api.set_ctx(ctx)
        recorder = Recorder()
        broker.adapters.append(recorder)
        monkeypatch.setitem(config.registry.dispatch_handlers, "AC", recorder.ac_handler)
        for hook in config.registry.setup_hooks:
            hook(ctx)
        traveller = time_machine.travel(datetime(2024, 1, 1, 17, tzinfo=UTC), tick=False)
        clock = traveller.start()
        house_ = House(ctx, recorder, jobs, clock)
        monkeypatch.setattr(net.presence, "probe", house_.probe)
        monkeypatch.setattr(net, "scan_presence", house_.lan_scan)
        monkeypatch.setattr(api, "dispatch", house_._record_dispatch(api.dispatch))
        yield house_
    finally:
        if traveller is not None:
            traveller.stop()
        broker.adapters.clear()
        broker.status_listeners.clear()
        vars(config).clear()
        vars(config).update(saved)
