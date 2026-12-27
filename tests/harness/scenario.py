"""The scenario tests' house: ``Simulator`` plus the people in it, orc's web page, and what the tests look at."""

import functools
import hashlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import time_machine
from orc_queue import CronJob

from orc import api, config
from orc import model as m
from orc.dal import net
from orc.interfaces import inbound
from orc.interfaces.runner import _build_flask
from orc.interfaces.web import group_log
from orc.log import ActiveThread, ActiveTrigger
from orc.security import FMDN_SERVICE_UUID
from orc.simulator import Simulator
from tests.harness import NOON, render


class ScenarioSimulator(Simulator):
    """A command to a light or AC is noted, but not carried out, so each scenario's commands are its own doing."""

    def __init__(self, clock: Any) -> None:
        super().__init__(clock)
        self._told = 0  # how much of the history ``commands`` has returned
        self.web = _build_flask(self.ctx).test_client()
        self.probed: list[list[str]] = []  # who each probe asked for
        self.network_calls: list[str] = []  # device calls made while a report was being handled, which holds up the next one
        self._handling_report = False
        self._on_network: set[str] = set()
        self._tags_answering: set[str] = set()
        self._tags_heard_in_scan: tuple[str, ...] = ()

    def do(self, what: Any) -> None:
        self._handling_report = isinstance(what, m.Status)
        try:
            super().do(what)
        finally:
            self._handling_report = False

    # Time

    def at(self, when: datetime) -> None:
        self.clock.move_to(when)

    def advance(self, delta: timedelta) -> None:
        self.at(api.local_now() + delta)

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

    def _send(self, handler: Any, ctx: m.AppContext, device: m.DeviceEnum, command: m.DeviceCommand) -> None:
        super()._send(self._note if device.kind in ("Light", "AC") else handler, ctx, device, command)

    def _note(self, ctx: m.AppContext, device: m.DeviceEnum, command: m.DeviceCommand) -> None:
        self._device_call(device.name)

    def _device_call(self, name: str) -> None:
        if self._handling_report:
            self.network_calls.append(name)

    def _guard(self, name: str, fn: Any) -> Any:
        @functools.wraps(fn)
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


@contextmanager
def scenario_simulator(config_dir: Path) -> Iterator[ScenarioSimulator]:
    """The house at noon, on this config. The config that was loaded is put back afterwards."""
    saved = dict(vars(config))
    with pytest.MonkeyPatch.context() as patch, time_machine.travel(NOON, tick=False) as clock:
        patch.setenv("ORC_CONFIG_DIR", str(config_dir))
        try:
            config.load()
            config.settings = config.settings._replace(jobs_db=":memory:")
            house = ScenarioSimulator(clock)
            for name in ("fetch_state", "speak", "pause", "play", "resume", "stop", "set_volume"):
                chromecast = config.providers.chromecast
                patch.setattr(chromecast, name, house._guard(f"chromecast.{name}", vars(chromecast)[name]))
            patch.setattr(net, "scan_presence", house._scan)
            patch.setattr(net, "_PROBE_SECONDS", 0)  # a tag that answers has already been heard
            patch.setattr(net.presence, "probe", functools.partial(house._probe, net.presence.probe))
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
