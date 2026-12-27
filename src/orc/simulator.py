"""orc without a real house, for the scenario tests: its real rules, plugins and scheduler, on stub devices."""

import copy
import itertools
from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from functools import partial
from typing import Any, override

from orc_engine import model as em
from orc_queue import AnyJob, Event, ManualCoordinator, aware
from orc_queue import api as oq

from orc import api, config
from orc import model as m
from orc.dal.scheduler import Scheduler
from orc.interfaces import runner
from orc.log import ActiveThread, ActiveTrigger, Log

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
        self._set_state: dict[str, SetState] = {"Light": hub.set_state, "Chromecast": speakers.set_state, "USB": usb.set_volume}
        for sensor in config.devices.Sensor:
            hub.put(sensor.value, {})  # it says only what it is told to
        send = config.registry.dispatch_handlers
        send.update({kind: partial(self._send, handler) for kind, handler in send.items()})
        api.init_db()
        api.set_ctx(self.ctx)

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
                config.providers.broker.report(what)
            case routine:
                ActiveTrigger.set(m.Trigger("sim", log_source=m.LogSource.MANUAL))
                routines = config.ad_hoc_routines | config.schedule_routines
                api.run_action(next(id for id, each in routines.items() if each is routine))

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

    _coordinator: ManualCoordinator[Any]  # type: ignore[assignment]

    @override
    def start(self, ctx: m.AppContext) -> None:
        self._coordinator = ManualCoordinator(*self.queues().values(), context=ctx)

    def run_until(self, when: datetime, tick: Callable[[datetime], None]) -> None:
        self._coordinator.run_until(aware(when), tick=tick)
