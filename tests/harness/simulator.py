"""The scenario tests' house: orc's real rules, plugins and scheduler on stub devices, with the people in it and orc's web page."""

import copy
import hashlib
import itertools
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial, wraps
from pathlib import Path
from types import SimpleNamespace
from typing import Any, override

import pytest
import time_machine
from orc_engine import model as em
from orc_queue import AnyJob, CronJob, Event, ManualCoordinator, aware
from orc_queue import api as oq

from orc import api, config
from orc import model as m
from orc.dal import net
from orc.dal.scheduler import Scheduler
from orc.interfaces import inbound, runner
from orc.interfaces.runner import _build_flask
from orc.interfaces.web import group_log
from orc.log import ActiveThread, ActiveTrigger, Log
from orc.security import FMDN_SERVICE_UUID
from tests.harness import NOON, render

type SetState = Callable[[m.DeviceEnum, Any], None]  # someone changes a device by hand, to a value orc could command

OPEN = "open"
CLOSED = "closed"
ACTIVE = "active"
INACTIVE = "inactive"

MAX_JOBS = 50  # in one run; only jobs that keep setting each other off get this far


class Attribute(StrEnum):
    """What a sensor says."""

    CONTACT = "contact"
    MOTION = "motion"
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    BATTERY = "battery"


class Simulator:
    """orc on the config already loaded, whose services must be stubs. ``do`` says what happens in the house, and ``history``
    is what orc did about it, in order: each command it sent and each line it logged. A command to a light or AC is noted, but
    not carried out, so each scenario's commands are its own doing. Jobs run only when told to, and move ``clock`` to their
    time."""

    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.history: list[m.DeviceCommand | m.Line] = []
        self._errors: list[Exception] = []
        self.scheduler = _ManualScheduler(config.settings.jobs_db, config.settings.tz)
        oq.on(self.scheduler.events, Event.FAILED, lambda *, error, **_: self._errors.append(error))
        self.ctx = m.AppContext(self.scheduler, api.runtime(), log=_RecordingLog(self.history))
        self.ctx.engine.evaluate = partial(self._evaluate, self.ctx.engine.evaluate)
        hub, speakers, usb = config.providers.broker, config.providers.chromecast, config.providers.audio
        self._set_state: dict[str, SetState] = {"Light": hub.set_state, "Chromecast": speakers.set_state, "USB": usb.set_volume}
        for sensor in config.devices.Sensor:
            hub.put(sensor.value, {})  # it says only what it is told to
        send = config.registry.dispatch_handlers
        send.update({kind: partial(self._send, handler) for kind, handler in send.items()})
        api.init_db()
        api.set_ctx(self.ctx)
        self._told = 0  # how much of the history ``commands`` has returned
        self.web = _build_flask(self.ctx).test_client()
        self.probed: list[list[str]] = []  # who each probe asked for
        self.network_calls: list[str] = []  # device calls made while a report was being handled, which holds up the next one
        self._handling_report = False
        self._on_network: set[str] = set()
        self._tags_answering: set[str] = set()
        self._tags_heard_in_scan: tuple[str, ...] = ()

    def start(self) -> None:
        runner.start_devices(self.ctx)
        self.scheduler.start(self.ctx)

    def do(self, what: m.DeviceCommand | m.Status | m.AdhocAction | m.Routine) -> None:
        """A command is someone changing a light or speaker by hand; a speaker takes a volume or a ``Playback``. A status
        is a sensor or button saying something: see ``status``. A routine is run as its button would."""
        match what:
            case em.Command(subject=devices, value=value):
                for device in devices.all():
                    self._set_state[device.kind](device, value)
            case m.Status():
                self._handling_report = True
                try:
                    config.providers.broker.report(what)
                finally:
                    self._handling_report = False
            case routine:
                ActiveTrigger.set(m.Trigger("sim", log_source=m.LogSource.MANUAL))
                routines = config.ad_hoc_routines | config.schedule_routines
                api.run_action(next(id for id, each in routines.items() if each is routine))

    # Time

    def at(self, when: datetime) -> None:
        self.clock.move_to(when)

    def advance(self, delta: timedelta) -> None:
        self.at(api.local_now() + delta)

    def waiting(self) -> list[AnyJob[Any]]:
        """The queued jobs that are not paused, soonest first."""
        jobs = [job for name in self.scheduler.queues() for job in self.scheduler.jobs(name) if not job.disable]
        return sorted(jobs, key=lambda job: job.run_at)

    def run_until(self, when: datetime) -> None:
        """Runs the jobs due by then, and any they queue. A job's error is raised, where the scheduler would only log it."""
        count = itertools.count(1)

        def tick(at: datetime) -> None:
            if next(count) > MAX_JOBS:
                raise RuntimeError(f"still going after {MAX_JOBS} jobs: something keeps setting itself off")
            self.clock.move_to(max(at, api.local_now()))  # never back, if a job was overdue

        try:
            self.scheduler.run_until(when, tick)
        finally:
            ActiveTrigger.clear()
            ActiveThread.clear()
        if self._errors:
            raise self._errors.pop(0)

    def run_ready_jobs(self) -> None:
        self.run_until(api.local_now())

    def run_all_jobs(self) -> None:
        """Runs jobs, and any they queue, until only repeating ones are left."""
        while jobs := [job for job in self.waiting() if not isinstance(job, CronJob)]:
            self.run_until(jobs[0].run_at)

    def run_scheduled(self, routine_id: str) -> None:
        """Runs the routine at its next time in the day's schedule, and none of the others."""
        api.rebuild_iot_schedule()
        jobs = sorted(self.scheduler.jobs(m.Queue.IOT), key=lambda job: job.run_at)
        chosen = next(job for job in jobs if job.payload.routine_id == routine_id)
        for job in jobs:
            if job is not chosen:
                self.scheduler.cancel(job.id, m.Queue.IOT)
        self.run_until(chosen.run_at)

    # People

    def hear_tags(self, *people: str) -> None:
        """These people's tags broadcast, and orc's Bluetooth listener hears them."""
        presence = net.presence
        for person in people:
            presence._index = net._eid_index(presence._tags, presence._clocks.copy(), presence._now())
            eid = next(eid for eid, (owner, _) in presence._index.items() if owner == person)
            presence._seen(None, SimpleNamespace(service_data={FMDN_SERVICE_UUID: bytes([0x40]) + eid}))

    def tags_answer(self, *people: str) -> None:
        """These people's tags are heard when orc next probes for them."""
        self._tags_answering = set(people)

    def on_network(self, *people: str) -> None:
        """These people, and nobody else, are on the network from now on."""
        self._on_network = set(people)

    def check_presence(self, *, network: tuple[str, ...] = (), tags: tuple[str, ...] = ()) -> None:
        """orc's hourly check, with these people on the network and these tags answering."""
        self.on_network(*network)
        self.tags_answer(*tags)
        inbound.check_presence_cron()

    def press_rescan(self, *, network: tuple[str, ...] = (), tags: tuple[str, ...] = ()) -> None:
        """The page's rescan button, with these people on the network and these tags heard while it scans."""
        self.on_network(*network)
        self._tags_heard_in_scan = tags
        self._press("run")

    def press_checkin(self, person: str) -> None:
        self._press(f"{person}/checkin")

    def press_expire(self, person: str) -> None:
        self._press(f"{person}/expire")

    # What the tests look at

    def commands(self) -> list[tuple[str, Any]]:
        """Each command to a light or AC since the last call."""
        commands = [each for each in self.history[self._told :] if not isinstance(each, m.Line)]
        self._told = len(self.history)
        return [(device.name, each.value) for each in commands if (device := each.subject.one()).kind in ("Light", "AC")]

    def print_history(self) -> None:
        """Everything orc did, in order. pytest shows it when a test fails."""
        for each in self.history:
            if isinstance(each, m.Line):
                print("log", each.text.plain())
            else:
                device = each.subject.one()
                print(f"set {device.kind}.{device.name} {each.value}")

    def present(self) -> set[str]:
        return api.present_names()

    def log_rows(self) -> list[tuple[str, str, list[str]]]:
        """Each row of the activity log as (source, head line, child lines), newest row first."""
        rows = group_log(self.ctx.log.lines())
        return [(row.head.source.value, render(row.head.text), [render(line.text) for line in row.children]) for row in rows]

    def activity(self) -> list[str]:
        """Every line of the activity log, newest row first."""
        return [line for _, head, children in self.log_rows() for line in (head, *children)]

    def _press(self, path: str) -> None:
        assert self.web.get(f"/api/presence/{path}").status_code == 200

    def _evaluate(self, evaluate: Callable[..., tuple[Any, ...]], items: Any, *, read: Any, changes: Any = ()) -> tuple[Any, ...]:
        """The engine's own, but a rule its cooldown holds back is an error, where orc would skip it and say nothing."""
        changes = tuple(changes)
        outcomes = evaluate(items, read=read, changes=changes)
        for watch in [outcome.watch for outcome in outcomes if isinstance(outcome, em.Cooldown) and outcome.count > 1]:
            if isinstance(watch.condition, em.Changed):
                continue  # a rule without "turns" looks at every report, and its cooldown is there to hold it back
            [step] = copy.deepcopy(watch.rule.steps)  # its "if" may remember what it is asked, so ask a copy
            if not step.holds(self.ctx.engine.world(read, changes)):
                continue  # its "if" is not met, so orc would have done nothing anyway
            device = step.command.subject.all()[0]
            what = f"a rule tried to set {device.kind}.{device.name} to {step.command.value}"
            again = f"again within its {watch.cooldown.total_seconds():.0f} second cooldown; orc would skip it"
            self._errors.append(RuntimeError(f"{what} {again}"))
        return outcomes

    def _send(self, handler: Callable[..., None], ctx: m.AppContext, device: m.DeviceEnum, command: m.DeviceCommand) -> None:
        self.history.append(command)
        if device.kind in ("Light", "AC"):
            self._device_call(device.name)
        else:
            handler(ctx, device, command)

    def _device_call(self, name: str) -> None:
        if self._handling_report:
            self.network_calls.append(name)

    def _guard(self, name: str, fn: Any) -> Any:
        @wraps(fn)
        def guarded(*args: Any, **kwargs: Any) -> Any:
            self._device_call(name)
            return fn(*args, **kwargs)

        return guarded

    def _probe(self, probe: Any, names: Any) -> None:
        if names:  # orc's probe returns at once for nobody
            self.probed.append(sorted(names))
        self.hear_tags(*sorted(set(names) & self._tags_answering))
        probe(names)

    def _scan(self, people: Any) -> tuple[set[str], list[Any]]:
        self.hear_tags(*self._tags_heard_in_scan)
        return set(self._on_network), []


def status(device: m.DeviceEnum, attribute: str, new: Any) -> m.Status:
    """The sensor or button says this. Its stub knows what it said before."""
    return m.Status(m.Device(str(device.value), device.name, device.kind), attribute, None, new, m.Source.EXTERNAL)


@contextmanager
def scenario_simulator(config_dir: Path) -> Iterator[Simulator]:
    """The house at noon, on this config. The config that was loaded is put back afterwards."""
    saved = dict(vars(config))
    with pytest.MonkeyPatch.context() as patch, time_machine.travel(NOON, tick=False) as clock:
        patch.setenv("ORC_CONFIG_DIR", str(config_dir))
        try:
            config.load()
            config.settings = config.settings._replace(jobs_db=":memory:")
            house = Simulator(clock)
            for name in ("fetch_state", "speak", "pause", "play", "resume", "stop", "set_volume"):
                chromecast = config.providers.chromecast
                patch.setattr(chromecast, name, house._guard(f"chromecast.{name}", vars(chromecast)[name]))
            patch.setattr(net, "scan_presence", house._scan)
            patch.setattr(net, "_PROBE_SECONDS", 0)  # a tag that answers has already been heard
            patch.setattr(net.presence, "probe", partial(house._probe, net.presence.probe))
            patch.setattr(ThreadPoolExecutor, "map", _map_in_order)
            house.start()
            for tag in config.tags:
                key = m.BleKey(eik=hashlib.sha256(tag.person.encode()).digest()[:16], anchor=1_700_000_000)  # any fixed second works
                net.presence.set_key(tag.person, key)
            try:
                yield house
            finally:
                house.print_history()
            assert not house.network_calls, f"device calls made while handling a report: {house.network_calls}"
        finally:
            vars(config).clear()
            vars(config).update(saved)


def _map_in_order(pool: Any, fn: Any, items: Any, **_: Any) -> Iterator[Any]:
    """Calls fn here, not on threads, so commands sent together are always in the same order. As with a thread, what fn does
    to the trigger and log thread does not reach the caller."""
    for item in items:
        trigger, thread = ActiveTrigger.get(), ActiveThread.get()
        try:
            yield fn(item)
        finally:
            ActiveTrigger.set(trigger)
            ActiveThread.set(thread)


class _RecordingLog(Log):
    def __init__(self, history: list[Any]) -> None:
        super().__init__(api.local_now, api.notify)
        self._history = history

    @override
    def write(self, *args: Any, **kwargs: Any) -> m.Line:
        line = super().write(*args, **kwargs)
        self._history.append(line)
        return line


class _ManualScheduler(Scheduler):
    """Has no threads: jobs wait for ``run_until``."""

    _coordinator: ManualCoordinator[Any]

    @override
    def start(self, ctx: m.AppContext) -> None:
        self._coordinator = ManualCoordinator(*self.queues().values(), context=ctx)

    def run_until(self, when: datetime, tick: Callable[[datetime], None]) -> None:
        self._coordinator.run_until(aware(when), tick=tick)
