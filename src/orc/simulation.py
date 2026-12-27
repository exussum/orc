"""orc without a real house, for ``orc-sim`` and the scenario tests: its real rules, plugins and scheduler, on stub devices."""

import copy
import itertools
import threading
from collections.abc import Callable, Collection
from dataclasses import replace
from datetime import datetime, tzinfo
from enum import StrEnum
from functools import partial
from types import ModuleType
from typing import Any, override

from orc_engine import cast as engine_cast
from orc_engine import model as em
from orc_queue import AnyJob, Event, ManualCoordinator, aware
from orc_queue import api as oq

from orc import alerts, api, config
from orc import model as m
from orc.dal import broker, interfaces, net
from orc.dal.scheduler import Scheduler
from orc.interfaces import runner
from orc.log import ActiveThread, ActiveTrigger, Log

type SetState = Callable[[m.DeviceEnum, Any], None]  # someone changes a device by hand, to a value orc could command
type Report = Callable[[m.Status], None]  # a sensor or button says something

OPEN = "open"
CLOSED = "closed"
ACTIVE = "active"
INACTIVE = "inactive"

MAX_JOBS = 1_000  # in one run; only jobs that keep setting each other off get this far


class Attribute(StrEnum):
    """What a sensor says."""

    CONTACT = "contact"
    MOTION = "motion"
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    BATTERY = "battery"
    STATE = "state"  # a leak sensor's


class Simulation:
    """orc on the config already loaded, whose services must be stubs. ``do`` says what happens in the house, and ``history``
    is what orc did about it, in order: each command it sent and each line it logged. What is done before ``start`` is how orc
    finds the house, so no rule sees it as a change. Jobs run only when told to, and move ``clock`` to their time."""

    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.history: list[m.DeviceCommand | m.Line] = []
        self._errors: list[Exception] = []
        self.scheduler = _ManualScheduler(config.settings.jobs_db, config.settings.tz)
        oq.on(self.scheduler.events, Event.FAILED, lambda *, error, **_: self._errors.append(error))
        self.ctx = m.AppContext(self.scheduler, api.runtime(), log=_RecordingLog(self.history))
        self.ctx.engine.evaluate = partial(self._evaluate, self.ctx.engine.evaluate)  # type: ignore[method-assign]
        hub, speakers, usb = config.providers.broker, config.providers.chromecast, config.providers.audio
        acs = {kind: stub.set_state for kind, stub in plugin_stubs("DEVICE_TYPES").items()}
        self._set_state: dict[str, SetState] = {"Light": hub.set_state, "Chromecast": speakers.set_state, "USB": usb.set_volume, **acs}
        others = {kind: stub.report for kind, stub in plugin_stubs("SENSORS").items()}
        self._report: dict[str, Report] = {"Sensor": hub.report, "Button": hub.report, **others}
        for sensor in config.devices.Sensor:
            hub.put(sensor.value, {})  # it says only what it is told to
        send = config.registry.dispatch_handlers
        send.update({kind: partial(self._send, handler) for kind, handler in send.items()})
        api.init_db()
        api.set_ctx(self.ctx)

    def start(self, home: Collection[str] = ()) -> None:
        """Starts orc, with these people home."""
        net.presence.mark(home, api.local_now())
        net.presence.report(api.local_now())  # so orc does not log them as arriving
        runner.start_devices(self.ctx)
        self.scheduler.start(self.ctx)
        self._report_readings()
        ActiveTrigger.clear()
        self.history.clear()  # connecting is not news

    def _report_readings(self) -> None:
        """Each sensor reports its temperature and humidity, as real ones keep doing. A rule that waits for one to cross a line
        has to be told which side it starts on."""
        for sensor in config.devices.Sensor:
            found = api.device_state(sensor.value)
            for name in (Attribute.TEMPERATURE, Attribute.HUMIDITY):
                if found and name in found.attributes:
                    for listener in broker.status_listeners:
                        listener(status(sensor, name, found.attributes[name]))

    def do(self, what: m.DeviceCommand | m.Status | m.AdhocAction | m.Routine) -> None:
        """A command is someone changing a light, AC or speaker by hand; a speaker takes a volume or a ``Playback``. A status
        is a sensor or button saying something: see ``status``. A routine is run now, without its delay."""
        match what:
            case em.Command(subject=devices, value=value):
                for device in devices.all():
                    self._set_state[device.kind](device, value)
            case m.Status():
                self._report[what.device.source](what)
            case routine:
                ActiveTrigger.set(m.Trigger("sim", log_source=m.LogSource.MANUAL))
                routines = config.ad_hoc_routines | config.schedule_routines
                api.run_action(next(id for id, each in routines.items() if each is routine), skip_delay=True)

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
        handler(ctx, device, command)


def status(device: m.DeviceEnum, attribute: str, new: Any) -> m.Status:
    """The sensor or button says this. Its stub knows what it said before."""
    return m.Status(m.Device(str(device.value), device.name, device.kind), attribute, None, new, m.Source.EXTERNAL)


def plugin_stubs(table: str) -> dict[str, ModuleType]:
    """The plugins' stubs that have this table of device types, by type: ``DEVICE_TYPES`` that someone can set by hand, or
    ``SENSORS`` that the hub does not have."""
    stubs = [plugin.backend for plugin in config.plugins if plugin.backend]
    return {kind: stub for stub in stubs for kind in getattr(stub, table, ())}


def load_config() -> None:
    """Loads the config, then swaps each service it names for the stub beside it, before anything can use one."""
    config.load(m.Secrets(), {})  # finds the services, whose stubs then give the secrets and the devices
    stubs: Any = interfaces.Provider(*map(_stub, config.providers))
    secrets = stubs.secrets.fetch_secrets()
    config.load(secrets, stubs.broker.discover(stubs.hub, secrets))
    config.providers = stubs
    config.plugins = tuple(replace(plugin, backend=plugin.backend and _stub(plugin.backend)) for plugin in config.plugins)
    alerts.render_alert_video = lambda text: b""  # the real one needs ffmpeg


def _stub(service: ModuleType) -> ModuleType:
    return engine_cast.module(f"{service.__name__.rpartition('.')[0]}.stub")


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
    """Has no threads: jobs wait for ``run_until``, and a service runs one round, enough to connect."""

    _coordinator: ManualCoordinator[Any]  # type: ignore[assignment]

    def __init__(self, jobs_db: str, tz: tzinfo) -> None:
        super().__init__(jobs_db, tz)
        self._connects: list[Callable[[threading.Event], None]] = []

    @override
    def service(self, fn: Callable[[threading.Event], None], *, name: str) -> None:
        self._connects.append(fn)

    @override
    def start(self, ctx: m.AppContext) -> None:
        self._coordinator = ManualCoordinator(*self.queues().values(), context=ctx)
        for connect in self._connects:
            connect(_OneRound())

    def run_until(self, when: datetime, tick: Callable[[datetime], None]) -> None:
        self._coordinator.run_until(aware(when), tick=tick)


class _OneRound(threading.Event):
    """A service's stop signal: waiting for the next round stops it."""

    @override
    def wait(self, timeout: float | None = None) -> bool:
        self.set()
        return True
