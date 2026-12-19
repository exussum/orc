import inspect
import pickle
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from orc_engine import model as em

from orc import api
from orc import model as m
from orc.dal.scheduler import Scheduler
from orc.interfaces import inbound
from orc.log import ActiveThread, ActiveTrigger, Log, continue_run
from tests.harness import Light

NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)
MANUAL = m.Trigger("press", log_source=m.LogSource.MANUAL)
EXTERNAL = m.Broker("16", origin="hubitat", log_source=m.LogSource.EXTERNAL)


@pytest.fixture
def log():
    return Log(lambda: NOW, MagicMock())


def test_open_gives_fresh_uuid():
    with ActiveThread.open() as thread:
        assert isinstance(thread, UUID)
        assert ActiveThread.get() == thread


def test_open_clears_on_exit():
    with ActiveThread.open():
        pass
    assert ActiveThread.get() is None


def test_open_clears_on_raise():
    with pytest.raises(RuntimeError), ActiveThread.open():
        raise RuntimeError("boom")
    assert ActiveThread.get() is None


def test_open_joins_current_thread():
    outer = ActiveThread.set(uuid4())
    with ActiveThread.open() as inner:
        assert inner == outer
    assert ActiveThread.get() == outer


def test_open_leaves_trigger_alone():
    previous = ActiveTrigger.set(MANUAL)
    with ActiveThread.open():
        assert ActiveTrigger.get() is previous


def test_thread_survives_trigger_change(log):
    ActiveTrigger.set(MANUAL)
    with ActiveThread.open() as thread:
        log.write("manual")
        ActiveTrigger.update(log_source=m.LogSource.PLUGIN)
        ActiveTrigger.set(EXTERNAL)
        log.write("external")
    assert [line.thread for line in log.lines()] == [thread, thread]


def test_carried_job_inherits_thread():
    seen = []
    ActiveTrigger.set(MANUAL)
    with ActiveThread.open() as thread:
        job = continue_run(lambda: seen.append((ActiveTrigger.get(), ActiveThread.get())))
    assert ActiveThread.get() is None
    job()
    assert seen == [(MANUAL, thread)]
    assert ActiveThread.get() is None


def _pickled_job(payload, *, ctx):
    return payload, ActiveTrigger.get(), ActiveThread.get()


def test_carry_pickles_with_trigger_and_thread():
    ActiveTrigger.set(MANUAL)
    with ActiveThread.open() as thread:
        job = continue_run(_pickled_job)
    # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- round-trips bytes this test just made
    restored = pickle.loads(pickle.dumps(job))
    assert restored.fn is _pickled_job
    assert list(inspect.signature(restored).parameters) == ["payload", "ctx"]
    assert restored("x", ctx=None) == ("x", MANUAL, thread)


def test_bare_carry_pickles_with_default_trigger():
    # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- round-trips bytes this test just made
    restored = pickle.loads(pickle.dumps(continue_run(_pickled_job)))
    _, trigger, _ = restored("x", ctx=None)
    assert trigger is ActiveTrigger.DEFAULT  # on_heard compares DEFAULT by identity


@pytest.fixture
def file_scheduler(tmp_path):
    return Scheduler(str(tmp_path / "jobs.sqlite"), UTC)


def test_cron_carries_trigger_not_thread(file_scheduler):
    seen = []
    ActiveTrigger.set(MANUAL)
    ActiveThread.set(uuid4())
    job = file_scheduler.cron(
        lambda: seen.append((ActiveTrigger.get(), ActiveThread.get())), "* * * * *", id="c", name="c", queue=m.Queue.ADHOC
    )
    job.fn()
    assert seen == [(MANUAL, None)]


def test_once_and_now_carry_thread(file_scheduler):
    seen = []

    def capture():
        seen.append((ActiveTrigger.get(), ActiveThread.get()))

    ActiveTrigger.set(MANUAL)
    thread = ActiveThread.set(uuid4())
    jobs = [file_scheduler.once(capture, NOW, queue=m.Queue.ADHOC), file_scheduler.now(capture, queue=m.Queue.ADHOC)]
    for job in jobs:
        ActiveTrigger.clear()
        ActiveThread.clear()
        job.fn()
    assert seen == [(MANUAL, thread), (MANUAL, thread)]


def test_bare_job_starts_without_thread(file_scheduler):
    seen = []
    job = file_scheduler.once(lambda: seen.append(ActiveThread.get()), NOW, queue=m.Queue.ADHOC)
    ActiveThread.set(uuid4())
    job.fn()
    assert seen == [None]


def test_dispatch_worker_inherits_thread():
    seen = []
    with patch.object(api, "_dispatch_one", side_effect=lambda job: seen.append(ActiveThread.get())):
        with ActiveThread.open() as thread:
            api.dispatch((em.Command(m.Devices(Light.KITCHEN), m.ON),), force=True)
    assert seen == [thread]


def test_write_takes_active_thread(log):
    ActiveTrigger.set(MANUAL)
    with ActiveThread.open() as thread:
        line = log.write("inside")
    assert line.thread == thread
    assert line.source is m.LogSource.MANUAL


def test_write_outside_thread_has_none(log):
    ActiveTrigger.set(MANUAL)
    assert log.write("alone").thread is None


def test_fresh_clears_inside_block():
    seen = []
    ActiveThread.set(uuid4())
    with ActiveThread.fresh():
        seen.append(ActiveThread.get())
    assert seen == [None]


def test_fresh_restores_after_block():
    outer = ActiveThread.set(uuid4())
    with ActiveThread.fresh():
        pass
    assert ActiveThread.get() == outer


def test_fresh_restores_on_raise():
    outer = ActiveThread.set(uuid4())
    with pytest.raises(RuntimeError), ActiveThread.fresh():
        raise RuntimeError("boom")
    assert ActiveThread.get() == outer


def test_expired_starts_fresh_thread(log):
    ActiveThread.set(uuid4())
    inbound.on_expired(queue=None, job=SimpleNamespace(name="x", id="x"), ctx=SimpleNamespace(log=log))
    [line] = log.lines()
    assert line.thread is None
    assert line.source is m.LogSource.SYSTEM


def test_cancelled_starts_fresh_thread(log):
    ActiveThread.set(uuid4())
    with patch.object(inbound.config, "ad_hoc_routines", {"job1": None}):
        inbound.on_cancelled(queue=None, job=SimpleNamespace(name="x", id="job1"), ctx=SimpleNamespace(log=log))
    [line] = log.lines()
    assert line.thread is None
    assert line.source is m.LogSource.MANUAL


def test_on_heard_idle_sets_query():
    seen = []

    def capture(names, when):
        seen.append(ActiveTrigger.get().name)

    with patch.object(api, "mark_present", side_effect=capture):
        inbound.on_heard("Rex", NOW)
    assert seen == ["ble"]


def test_on_heard_thread_keeps_default():
    ActiveThread.set(uuid4())
    with patch.object(api, "mark_present"):
        inbound.on_heard("Rex", NOW)
    assert ActiveTrigger.get() is ActiveTrigger.DEFAULT


def test_on_heard_in_run_keeps_trigger():
    seen = []
    ActiveTrigger.set(MANUAL)

    def capture(names, when):
        seen.append((ActiveTrigger.get(), ActiveThread.get()))

    with ActiveThread.open() as thread:
        with patch.object(api, "mark_present", side_effect=capture):
            inbound.on_heard("Rex", NOW)
    assert seen == [(MANUAL, thread)]


def test_write_lines_newest_first(log):
    ActiveTrigger.set(MANUAL)
    log.write("first")
    log.write("second")
    assert [line.text for line in log.lines()] == ["second", "first"]


def test_write_external_adds_collapse(log):
    ActiveTrigger.set(EXTERNAL)
    assert m.Collapse() in log.write("changed").metadata


def test_write_other_broker_no_collapse(log):
    ActiveTrigger.set(m.Broker("x", origin="yolink", log_source=m.LogSource.PLUGIN))
    assert m.Collapse() not in log.write("changed").metadata


def test_write_notification_adds_notified(log):
    ActiveTrigger.set(MANUAL)
    line = log.write("bell", notification=m.Notification(("x",)))
    assert m.Notified() in line.metadata
    assert log._notify.call_args.args == ("bell", m.Notification(("x",)))


def test_write_link_and_skipped_attrs(log):
    ActiveTrigger.set(MANUAL)
    line = log.write("meh", link="/a", skipped="quiet")
    assert {m.Link("/a"), m.Skipped("quiet")} <= line.metadata


def test_log_keeps_newest_size(log):
    ActiveTrigger.set(MANUAL)
    for i in range(Log.SIZE + 5):
        log.write(str(i))
    lines = log.lines()
    assert len(lines) == Log.SIZE
    assert lines[0].text == str(Log.SIZE + 4)
