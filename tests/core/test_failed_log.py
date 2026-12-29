import functools
import itertools
from datetime import UTC, datetime
from uuid import uuid4

import orc_queue as oq
import pytest
import time_machine

from orc.interfaces import inbound
from orc.log import ActiveThread
from tests.harness import texts

FAILED_PREFIX = "Failed:"


@pytest.fixture(autouse=True)
def _listeners(ctx):
    # Same registration as Scheduler.start(), without its thread: the real events drive the real listeners.
    inbound._failing.clear()
    ctx.scheduler.add_listener(oq.Event.FAILED, inbound.on_failed)
    ctx.scheduler.add_listener(oq.Event.SUCCEEDED, inbound.on_succeeded)
    for event, fn in ctx.scheduler._listeners:
        oq.on(ctx.scheduler.events, event, functools.partial(fn, ctx=ctx))
    yield
    inbound._failing.clear()


def _failures(ctx):
    return [line for line in ctx.log.lines() if line.text.template == "Failed: {id!c}: {exc}"]


def _boom():
    raise ValueError("bad input")


def _run(ctx, until):
    ctx.scheduler._coordinator.run_until(until, tick=lambda when: None)


def test_one_off_failure_logs_name_and_error(ctx):
    ctx.scheduler.now(_boom, name="Boom")
    _run(ctx, datetime.now(UTC))
    assert [t for t in texts(ctx) if t.startswith(FAILED_PREFIX)] == ["Failed: `Boom`: bad input"]


def test_every_one_off_failure_is_logged(ctx):
    ctx.scheduler.now(_boom, name="Boom")
    ctx.scheduler.now(_boom, name="Boom")
    _run(ctx, datetime.now(UTC))
    assert len(_failures(ctx)) == 2


def test_failure_without_text_logs_its_class_name(ctx):
    def silent():
        raise KeyError()

    ctx.scheduler.now(silent, name="Silent")
    _run(ctx, datetime.now(UTC))
    assert [t for t in texts(ctx) if t.startswith(FAILED_PREFIX)] == ["Failed: `Silent`: KeyError"]


def _needs_person(person):
    pass


def test_orc_queue_raised_type_error_is_logged(ctx):
    job = ctx.scheduler.now(_boom, name="Needs person")
    job.fn = _needs_person  # orc_queue calls it with no arguments: the TypeError comes from orc_queue's run
    _run(ctx, datetime.now(UTC))
    assert [t for t in texts(ctx) if t.startswith(FAILED_PREFIX)] == [
        "Failed: `Needs person`: _needs_person() missing 1 required positional argument: 'person'"
    ]


def test_failure_lands_in_the_job_log_thread(ctx):
    thread = uuid4()
    ActiveThread.set(thread)
    ctx.scheduler.now(_boom, name="Boom")
    ActiveThread.clear()
    _run(ctx, datetime.now(UTC))
    (line,) = _failures(ctx)
    assert line.thread == thread


_CLOCK = datetime(2026, 1, 5, 12, 0, 30, tzinfo=UTC)


class _Clock:
    def __init__(self):
        self._travel = None

    def move(self, when):
        if self._travel:
            self._travel.stop()
        self._travel = time_machine.travel(when, tick=False)
        self._travel.start()
        return when

    def stop(self):
        if self._travel:
            self._travel.stop()


def _cron(ctx, outcomes, name="Flaky"):
    def flaky():
        if next(outcomes):
            raise RuntimeError("down")

    return ctx.scheduler.cron(flaky, "* * * * *", id="flaky-{uuid}", name=name)


@pytest.fixture
def clock():
    clock = _Clock()
    clock.move(_CLOCK)
    yield clock
    clock.stop()


def _cron_run(ctx, clock, minutes):
    ctx.scheduler._coordinator.run_until(datetime(2026, 1, 5, 12, minutes, 0, tzinfo=UTC), tick=clock.move)


def test_repeating_job_failing_twice_logs_once(ctx, clock):
    _cron(ctx, itertools.repeat(True))
    _cron_run(ctx, clock, 3)
    assert len(_failures(ctx)) == 1


def test_fail_succeed_fail_logs_twice(ctx, clock):
    _cron(ctx, iter([True, False, True]))
    _cron_run(ctx, clock, 3)
    assert len(_failures(ctx)) == 2


def test_each_repeating_job_keeps_its_own_streak(ctx, clock):
    _cron(ctx, itertools.repeat(True), name="Flaky A")
    _cron(ctx, itertools.repeat(True), name="Flaky B")
    _cron_run(ctx, clock, 3)
    assert sorted(line.text.values["id"] for line in _failures(ctx)) == ["Flaky A", "Flaky B"]
