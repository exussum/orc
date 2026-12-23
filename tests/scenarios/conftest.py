"""Scenario harness: boots orc's real loader from tests/harness/fixtures/scenarios, routes
sensor messages through the broker's receive path, and records the light commands
that reach the adapter. Queued jobs are held until ``House.drain_job_queue()`` runs them.
"""

import contextlib
import functools
import hashlib
import itertools
import json
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
import time_machine

from orc import api, config, decorators
from orc import model as m
from orc.dal import broker, net, sqlite
from orc.dal.mqtt import hubitat
from orc.interfaces import inbound
from orc.interfaces.runner import _build_flask
from orc.interfaces.web import group_log
from orc.log import ActiveThread, ActiveTrigger, LogContext
from orc.security import FMDN_SERVICE_UUID
from tests.harness import SCENARIOS, render

# Device targets from config.ccfg mapped to fixed ids; a target missing here is a virtual device.
ZIGBEE = {
    "bedroom lamp": ("3", frozenset()),
    "living room desk": ("2", frozenset()),
    "entrance motion": ("5", frozenset()),
    "patio door": ("7", frozenset()),
    "front door": ("8", frozenset()),
    "scene": ("6", frozenset()),
}


def _members() -> Iterator[Any]:
    yield from config.devices.Light
    yield from config.devices.Sensor
    yield from config.devices.Button


class Recorder:
    """Stands in for a broker adapter: turns scenario messages into statuses and
    records every light command it is asked to send."""

    namespaces: tuple[str, ...] = ("scenario",)
    device_types: tuple[str, ...] = ("Light",)

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.states: dict[str, m.DeviceState] = {}

    def ac_handler(self, ctx: Any, device: m.DeviceEnum, command: Any) -> None:
        """Stands in for the LG AC transport: records the AC command and sends nothing."""
        self.sent.append((device.name, command.value))

    def snapshot(self) -> tuple[m.DeviceState, ...]:
        return tuple(self.states.values())

    def encode(self, device: m.DeviceEnum, command: Any) -> tuple[()]:
        self.sent.append((device.name, command))
        return ()

    def decode(self, topic: str, doc: dict[str, Any]) -> tuple[m.Status, ...]:
        device_id = topic.rsplit("/", 1)[-1]
        name = next((m_.name for m_ in _members() if m_.value == device_id), device_id)
        device = m.Device(device_id, name, "hubitat")
        attribute, value = doc["attribute"], doc["value"]
        previous = self.states.get(device_id)
        old = previous.attributes.get(attribute) if previous else None
        attributes = {**(previous.attributes if previous else {}), attribute: value}
        self.states[device_id] = m.DeviceState(device, attributes, None)
        return (m.Status(device, attribute, old, value, hubitat.HubitatSource.HUBITAT),)


class NetworkGuard:
    """Records each device call made while a status is being handled on the broker's network thread.
    Slow device work belongs on the job queue, so a call here means a listener blocks the network thread."""

    def __init__(self) -> None:
        self.active = False
        self.calls: list[str] = []

    def wrap(self, name: str, fn: Any) -> Any:
        @functools.wraps(fn)
        def guarded(*args: Any, **kwargs: Any) -> Any:
            if self.active:
                self.calls.append(name)
            return fn(*args, **kwargs)

        return guarded


class Job(NamedTuple):
    func: Any
    payload: Any
    when: datetime | None  # None means due now
    meta: LogContext  # the trigger and log thread active at queue time, as the real scheduler stores them


class Jobs:
    """Stands in for the Scheduler. Only ``now`` and ``once`` queue work, each with ``LogContext.active()`` as its meta,
    as the real scheduler stores it, so a job runs with the trigger and log thread active when queued.
    ``sync`` keeps the routine schedule for ``House.run_scheduled`` without queueing it; every other scheduler
    call is a no-op because scenarios drive the house, not the timers."""

    def __init__(self) -> None:
        self.pending: dict[str, Job] = {}
        self.synced: dict[Any, list[Any]] = {}
        self._ids = itertools.count(1)

    def now(self, func: Any, payload: Any = None, *, name: str | None = None, queue: Any = None) -> None:
        self.pending[f"job-{next(self._ids)}"] = Job(func, payload, None, LogContext.active())

    def once(
        self, func: Any, when: datetime, payload: Any = None, *, id: str | None = None, name: str | None = None, queue: Any = None
    ) -> None:
        self.pending[id or f"job-{next(self._ids)}"] = Job(func, payload, when, LogContext.active())  # a fixed id replaces the queued job

    # The rest of the Scheduler surface the app calls. Scenarios drive the house, not the timers, so these do nothing.
    def cron(self, *args: Any, **kwargs: Any) -> None: ...
    def sync(self, jobs: Any, queue: Any = None) -> None:
        self.synced[queue] = list(jobs)

    def cancel(self, *args: Any, **kwargs: Any) -> None: ...
    def jobs(self, *args: Any, **kwargs: Any) -> tuple[()]:
        return ()

    def queues(self, *args: Any, **kwargs: Any) -> None: ...
    def pause_job(self, *args: Any, **kwargs: Any) -> None: ...
    def pause_queue(self, *args: Any, **kwargs: Any) -> None: ...
    def release_queue(self, *args: Any, **kwargs: Any) -> None: ...
    def resume(self, *args: Any, **kwargs: Any) -> None: ...
    def run_now(self, *args: Any, **kwargs: Any) -> None: ...
    def service(self, *args: Any, **kwargs: Any) -> None: ...
    def start(self, *args: Any, **kwargs: Any) -> None: ...
    def add_listener(self, *args: Any, **kwargs: Any) -> None: ...


def _run_job(meta: LogContext, fn: Any, payload: Any, ctx: m.AppContext) -> None:
    """Runs a queued job under its meta's trigger and log thread, then clears both so the test thread starts clean."""
    meta.activate()
    try:
        fn(payload, ctx=ctx)
    finally:
        ActiveTrigger.clear()
        ActiveThread.clear()


class House:
    """The driver tests use: every action a person or the house takes, and every thing they can observe."""

    def __init__(self, ctx: m.AppContext, recorder: Recorder, jobs: Jobs, clock: Any, network: NetworkGuard) -> None:
        self.ctx = ctx
        self.recorder = recorder
        self.jobs = jobs
        self.clock = clock
        self.network = network
        self.web = _build_flask(ctx).test_client()
        self.probed: list[list[str]] = []  # who the BLE probe was asked about
        self.ble_answering: set[str] = set()  # tagged people the BLE probe hears
        self.lan_answering: set[str] = set()  # people the LAN scan finds
        self.ble_in_scan: tuple[str, ...] = ()  # tagged people heard while a LAN scan runs

    def report(self, device: str, attribute: str, value: Any) -> None:
        """Deliver a status for the configured device named ``device``, e.g. ``HALL``."""
        payload = json.dumps({"attribute": attribute, "value": value}).encode()
        device_id = next(m_.value for m_ in _members() if m_.name == device)
        self.network.active = True
        try:
            broker.receive(f"scenario/{device_id}", payload)
        finally:
            self.network.active = False

    def _run(self, key: str) -> None:
        job = self.jobs.pending.pop(key)
        _run_job(job.meta, job.func, job.payload, self.ctx)

    def run_next_job(self) -> None:
        """Run the queued job due first, only that one. A job with no time is due now; a delayed one at its time."""
        key = min(self.jobs.pending, key=lambda k: self.jobs.pending[k].when or api.local_now())
        when = self.jobs.pending[key].when
        if when is not None and when > api.local_now():
            self.clock.move_to(when)
        self._run(key)

    def run_ready_jobs(self) -> None:
        """Run the jobs that are due now, leaving delayed ones (the cleanup) queued."""
        while ready := [k for k, job in self.jobs.pending.items() if job.when is None]:
            self._run(ready[0])

    def run_scheduled(self, routine_id: str) -> None:
        """Build the routine schedule and run routine_id's next job at its time, as the scheduler would."""
        api.rebuild_iot_schedule()
        job = min((j for j in self.jobs.synced[m.Queue.IOT] if j.payload.routine_id == routine_id), key=lambda j: j.run_at)
        self.clock.move_to(job.run_at)
        _run_job(job.meta, job.fn, job.payload, self.ctx)

    def drain_job_queue(self) -> None:
        """Run queued work in time order until none is left."""
        while self.jobs.pending:
            self.run_next_job()

    def commands(self) -> list[tuple[str, Any]]:
        sent, self.recorder.sent = self.recorder.sent, []
        return sent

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
        return [
            (row.head.source.value, render(row.head.text), [render(line.text) for line in row.children])
            for row in group_log(self.ctx.log.lines())
        ]

    def activity(self) -> list[str]:
        """Every line in the activity log, newest row first, as its text."""
        return [render(line.text) for row in group_log(self.ctx.log.lines()) for line in (row.head, *row.children)]


def _inline_map(self, func, items, **kwargs):
    """Runs items on the calling thread, restoring the caller's trigger and log thread after each, as a pool worker does."""
    for item in items:
        trigger, thread = ActiveTrigger.get(), ActiveThread.get()
        try:
            yield func(item)
        finally:
            ActiveTrigger.set(trigger)
            ActiveThread.set(thread)


@pytest.fixture
def house(monkeypatch):
    saved = dict(vars(config))  # config is a process-wide singleton; put it back afterwards
    conn = sqlite3.connect(":memory:")
    try:
        monkeypatch.setattr(decorators, "connection", lambda: contextlib.nullcontext(conn))
        sqlite.init_db()
        monkeypatch.setenv("ORC_CONFIG_DIR", str(SCENARIOS))
        config.load(m.Secrets(), ZIGBEE)
        net.presence.__init__()  # BLE presence is process-wide state; start each scenario empty
        net.presence.start(config.tags, config.settings.tz, inbound.on_heard)
        for tag in config.tags:
            eik = hashlib.sha256(tag.person.encode()).digest()[:16]
            net.presence.set_key(tag.person, m.BleKey(eik=eik, anchor=1_700_000_000))  # the tags' clock zero; any fixed second works

        jobs = Jobs()
        ctx = m.AppContext(jobs, api.runtime())
        api.set_ctx(ctx)
        recorder = Recorder()
        network = NetworkGuard()
        chromecast = config.providers.chromecast
        for name in ("fetch_state", "speak", "pause", "play", "resume", "stop", "set_volume"):
            monkeypatch.setattr(chromecast, name, network.wrap(f"chromecast.{name}", vars(chromecast)[name]))
        recorder.encode = network.wrap("encode", recorder.encode)
        recorder.ac_handler = network.wrap("ac_handler", recorder.ac_handler)
        broker.adapters.append(recorder)
        monkeypatch.setitem(config.registry.dispatch_handlers, "AC", recorder.ac_handler)
        for hook in config.registry.setup_hooks:
            hook(ctx)
        with time_machine.travel(datetime(2024, 1, 1, 17, tzinfo=UTC), tick=False) as clock:
            house_ = House(ctx, recorder, jobs, clock, network)
            monkeypatch.setattr(net.presence, "probe", house_.probe)
            monkeypatch.setattr(net, "scan_presence", house_.lan_scan)
            # dispatch sends a call's commands on a thread pool; run them in order so the recorded order is fixed
            monkeypatch.setattr(ThreadPoolExecutor, "map", _inline_map)
            yield house_
            assert not network.calls, f"device calls made on the network thread: {network.calls}"
    finally:
        conn.close()
        vars(config).clear()
        vars(config).update(saved)
