import copy
import itertools
import os
import string
import tempfile
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from functools import cache, partial, wraps
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, override
from unittest.mock import patch
from uuid import UUID

import orc_queue as oq
import time_machine
from orc_engine import cast
from orc_engine import model as em
from orc_queue import AnyJob, ManualCoordinator, aware

import orc
from orc import alerts, api, config, security
from orc import model as m
from orc.dal import net
from orc.dal.scheduler import Scheduler
from orc.interfaces import inbound
from orc.interfaces.runner import Boot, _build_flask, _start_services
from orc.kernel.declarations import Declaration
from orc.kernel.loader import pick_services
from orc.log import ActiveThread, ActiveTrigger
from orc.log import Log as ActivityLog
from orc.security import FMDN_SERVICE_UUID, fmdn_eids
from orc_extras.lg_ac.dal.mqtt import stub as lg_ac
from orc_extras.yolink.dal import stub as yolink

OPEN = "open"
CLOSED = "closed"
ACTIVE = "active"
INACTIVE = "inactive"

MAX_JOBS = 50

_load_ca = cache(security.load_ca)  # slow, and the stub's key never changes


class Attribute(StrEnum):
    CONTACT = "contact"
    MOTION = "motion"
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    BATTERY = "battery"


@dataclass(frozen=True)
class Event:
    # not a NamedTuple: those of different types can compare equal

    at: str
    thread: UUID | None = field(default=None, kw_only=True, compare=False, repr=False)


@dataclass(frozen=True)
class Log(Event):
    source: str
    text: str


@dataclass(frozen=True)
class Set(Event):
    device: str
    value: Any


@dataclass(frozen=True)
class Push(Event):
    title: str
    body: str


@dataclass(frozen=True)
class Probe(Event):
    people: str


class Simulator:
    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.history: list[Event] = []
        self.tag_keys = {tag.person: config.providers.findhub.identity_key(tag.name) for tag in config.tags}
        self._errors: list[Exception] = []
        self.scheduler = _ManualScheduler(config.settings.jobs_db, config.settings.tz)
        oq.on(self.scheduler.events, oq.Event.FAILED, lambda *, error, **_: self._errors.append(error))
        self.ctx = m.AppContext(self.scheduler, api.runtime(), log=_RecordingLog(self._note))
        self.ctx.engine.evaluate = partial(self._evaluate, self.ctx.engine.evaluate)  # type: ignore[method-assign]
        hub, speakers, usb = config.providers.broker, config.providers.chromecast, config.providers.audio
        self._set_state: dict[str, Callable[[m.DeviceEnum, Any], None]] = {
            "Light": hub.set_state,
            "AC": lg_ac.set_state,
            "Chromecast": speakers.set_state,
            "USB": usb.set_volume,
        }
        for sensor in config.devices.Sensor:
            hub.put(sensor.value, {})  # drops the stub's made-up readings
        send = config.registry.dispatch_handlers
        send.update({kind: partial(self._send, handler) for kind, handler in send.items()})
        api.init_db()
        api.set_ctx(self.ctx)
        self.web = _build_flask(self.ctx).test_client()
        self.network_calls: list[str] = []  # device calls made while a report was being handled, which holds up the next one
        self._handling_report = False
        self._on_network: set[str] = set()
        self._tags_answering: set[str] = set()
        self._tags_heard_in_scan: tuple[str, ...] = ()

    def start(self) -> None:
        _start_services(self.ctx, Boot())
        self.run_ready_jobs()
        self.history.clear()
        self.ctx.log.clear()

    def do(self, what: m.DeviceCommand | m.Status | m.AdhocAction | m.Routine) -> None:
        match what:
            case em.Command(subject=devices, value=value):
                for device in devices.all():
                    self._set_state[device.kind](device, value)
            case m.Status(device=m.Device(source="Leak")):
                yolink.report(self.ctx, what)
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

    def at(self, when: datetime) -> None:
        self.run_until(when)
        self.clock.shift(when - api.local_now())
        self.history.clear()

    def wait(self, **delta: int) -> None:
        self.run_until(api.local_now() + timedelta(**delta))

    def waiting(self) -> list[AnyJob[Any]]:
        jobs = [job for name in self.scheduler.queues() for job in self.scheduler.jobs(name) if not job.disable]
        return sorted(jobs, key=lambda job: job.run_at)

    def run_until(self, when: datetime) -> None:
        count = itertools.count(1)

        def tick(at: datetime) -> None:
            nonlocal count
            if at > api.local_now():  # moving to the same time again would shuffle the jobs due then
                self.clock.shift(at - api.local_now())  # move_to sets TZ each time, and macOS is slow at that with every core busy
                count = itertools.count(1)
            elif next(count) > MAX_JOBS:
                raise RuntimeError(f"still going after {MAX_JOBS} jobs at once: something keeps setting itself off")

        try:
            self.scheduler.run_until(when, tick)
        finally:
            ActiveTrigger.clear()
            ActiveThread.clear()
        if self._errors:
            raise self._errors.pop(0)

    def run_ready_jobs(self) -> None:
        self.run_until(api.local_now())

    def hear_tags(self, *people: str) -> None:
        presence = net.presence
        for person in people:
            key = self.tag_keys[person]
            eid = fmdn_eids(key.eik, int(api.local_now().timestamp()) - key.anchor)[0]
            presence._index = net._eid_index(presence._tags, presence._clocks.copy(), presence._now())
            presence._seen(None, SimpleNamespace(service_data={FMDN_SERVICE_UUID: bytes([0x40]) + eid}))  # type: ignore[arg-type]

    def tags_answer(self, *people: str) -> None:
        self._tags_answering = set(people)

    def on_network(self, *people: str) -> None:
        self._on_network = set(people)

    def arrive(self, person: str) -> None:
        self._on_network.add(person)
        self.press_checkin(person)

    def leave(self, person: str) -> None:
        self._on_network.discard(person)
        self.press_expire(person)

    def check_presence(self) -> None:
        inbound.check_presence_cron(None, ctx=self.ctx)

    def press_rescan(self, *heard: str) -> None:
        self._tags_heard_in_scan = heard
        self._press("presence/run")

    def press_checkin(self, person: str) -> None:
        self._press(f"presence/{person}/checkin")

    def press_expire(self, person: str) -> None:
        self._press(f"presence/{person}/expire")

    def press_routine(self, routine_id: str) -> None:
        self._press(f"run/{routine_id}")

    def press_theme(self, name: str) -> None:
        today = api.local_now().date().isoformat()
        assert self.web.post("/api/schedule/theme", data={"theme": name, "start": today, "end": today}).status_code == 200

    def events(self, *kinds: type[Event]) -> list[Event]:
        return [each for each in self.history if isinstance(each, kinds or Event)]

    def rows(self, *kinds: type[Event]) -> list[list[Event]]:
        rows: dict[Any, list[Event]] = {}
        for number, each in enumerate(self.events(*kinds)):
            rows.setdefault(each.thread or number, []).append(each)
        return list(rows.values())

    def _press(self, path: str) -> None:
        assert self.web.get(f"/api/{path}").status_code == 200

    def _note(self, kind: type[Event], *what: Any) -> None:
        self.history.append(kind(f"{api.local_now():%H:%M}", *what, thread=ActiveThread.get()))

    def _evaluate(self, evaluate: Callable[..., tuple[Any, ...]], items: Any, *, read: Any, changes: Any = ()) -> tuple[Any, ...]:
        changes = tuple(changes)
        outcomes = evaluate(items, read=read, changes=changes)
        for watch in [outcome.watch for outcome in outcomes if isinstance(outcome, em.Cooldown) and outcome.count > 1]:
            if isinstance(watch.condition, em.Changed):
                continue  # a rule without "turns" looks at every report, and its cooldown is there to hold it back
            (step,) = copy.deepcopy(watch.rule.steps)  # its "if" may remember what it is asked, so ask a copy
            if not step.holds(self.ctx.engine.world(read, changes)):
                continue
            device = step.command.subject.all()[0]
            what = f"a rule tried to set {device.kind}.{device.name} to {step.command.value}"
            again = f"again within its {watch.cooldown.total_seconds():.0f} second cooldown; orc would skip it"
            self._errors.append(RuntimeError(f"{what} {again}"))
        return outcomes

    def _send(self, handler: Callable[..., None], ctx: m.AppContext, device: m.DeviceEnum, command: m.DeviceCommand) -> None:
        self._note(Set, device.name, command.value)
        if device.kind in ("Light", "AC"):
            self._device_call(device.name)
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
        if names:
            self._note(Probe, ", ".join(sorted(names)))
        self.hear_tags(*sorted(set(names) & self._tags_answering))
        probe(names)

    def _scan(self, people: Any) -> tuple[set[str], list[Any]]:
        self.hear_tags(*self._tags_heard_in_scan)
        return set(self._on_network), []

    def _push(self, subscription: m.PushSubscription, title: str, body: str, notification: m.Notification) -> None:
        self._note(Push, title, body)


def status(device: m.DeviceEnum, attribute: str, new: Any) -> m.Status:
    return m.Status(m.Device(str(device.value), device.name, device.kind), attribute, None, new, m.Source.EXTERNAL)


@contextmanager
def simulator(config_dir: Path, now: datetime) -> Iterator[Simulator]:
    with (
        patch.dict(os.environ, ORC_CONFIG_DIR=str(config_dir), ORC_QUIET_STUBS="1"),  # first, as travel undoes TZ itself
        time_machine.travel(now, tick=False) as clock,
        patch.dict(vars(config)),
        patch.object(orc, "pick_services", _pick_stubs),
        patch.object(net, "_PROBE_SECONDS", 0),  # a tag that answers has already been heard
        patch.object(ThreadPoolExecutor, "map", _map_in_order),
        patch.object(alerts, "render_alert_video", lambda text: b""),
        patch.object(security, "load_ca", _load_ca),
        tempfile.TemporaryDirectory() as folder,
    ):
        config.load()
        config.settings = config.settings._replace(jobs_db=f"{folder}/jobs.sqlite", media_dir=folder)
        hooks = config.registry.setup_hooks
        hooks[:] = [hook for hook in hooks if hook.__module__ != "orc_extras.gmail_sorter"]  # has no stub: it would log in to Gmail
        lg_ac.reset()
        house = Simulator(clock)
        api.subscribe_push(m.PushSubscription("phone", "", ""))
        chromecast = config.providers.chromecast
        calls = ("fetch_state", "speak", "pause", "play", "resume", "stop", "set_volume")
        with (
            patch.multiple(chromecast, **{name: house._guard(f"chromecast.{name}", vars(chromecast)[name]) for name in calls}),
            patch.object(config.providers.push, "send", house._push),
            patch.object(net, "scan_presence", house._scan),
            patch.object(net.presence, "probe", partial(house._probe, net.presence.probe)),
        ):
            yield house


def render(text: m.Text) -> str:
    return _RENDER.format(text.template, **text.values)


def _pick_stubs(declarations: Mapping[str, Declaration], overrides: dict[str, dict[str, ModuleType]]) -> dict[type[Any], Any]:
    return {kind: kind(*map(_stub, services)) for kind, services in pick_services(declarations, overrides).items()}


def _stub(service: ModuleType) -> ModuleType:
    return cast.module(f"{service.__name__.rpartition('.')[0]}.stub")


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


class _RecordingLog(ActivityLog):
    def __init__(self, note: Callable[..., None]) -> None:
        super().__init__(api.local_now, api.notify)
        self._note = note

    @override
    def write(self, *args: Any, **kwargs: Any) -> m.Line:
        line = super().write(*args, **kwargs)
        self._note(Log, line.source.value, render(line.text))
        return line


class _ManualScheduler(Scheduler):
    _coordinator: ManualCoordinator[Any]  # type: ignore[assignment]

    @override
    def start(self, ctx: m.AppContext) -> None:
        self._coordinator = ManualCoordinator(*self.queues().values(), context=ctx)
        for event, heard in self._listeners:
            oq.on(self.events, event, partial(heard, ctx=ctx))

    @override
    def service(self, fn: Callable[..., None], *, name: str) -> None:
        pass

    @override
    def resume(self) -> None:
        pass

    def run_until(self, when: datetime, tick: Callable[[datetime], None]) -> None:
        self._coordinator.run_until(aware(when), tick=tick)


class _RenderFormatter(string.Formatter):
    @override
    def convert_field(self, value: Any, conversion: str | None) -> Any:
        return f"`{value}`" if conversion == "c" else super().convert_field(value, conversion)


_RENDER = _RenderFormatter()
