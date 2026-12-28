from datetime import timedelta
from uuid import uuid4

import pytest
from orc_engine import model as em

from orc import api, config
from orc import model as m
from orc.interfaces import runner
from orc.log import ActiveThread, ActiveTrigger, LogContext
from tests.harness import SCENARIOS
from tests.harness.simulator import ACTIVE, CLOSED, INACTIVE, OPEN, Attribute, scenario_simulator, status


@pytest.fixture
def house():
    with scenario_simulator(SCENARIOS) as house:
        yield house


@pytest.fixture
def noted():
    return []


@pytest.fixture
def at_start(monkeypatch):
    """Has a plugin do this while orc starts."""

    def add(fn):
        start_devices = runner.start_devices

        def start(ctx):
            start_devices(ctx)
            fn(ctx)

        monkeypatch.setattr(runner, "start_devices", start)

    return add


def _note(payload):
    noted, value = payload
    noted.append(value)


def _fail(payload):
    raise ValueError("broken")


def test_history_holds_lines_then_commands(house):
    house.do(config.ad_hoc_routines["AD_HOC_BEDROOM_ON"])
    house.run_ready_jobs()
    line, *commands = house.history
    assert isinstance(line, m.Line)
    assert sorted((command.subject.one().name, command.value) for command in commands) == [("DEN", m.OFF), ("LAMP", m.ON)]


@pytest.mark.parametrize(
    ("value", "volume", "playback"),
    [(30, 30, m.Playback.STOPPED), (m.Playback.PLAYING, 0, m.Playback.PLAYING), (m.Playback.PAUSED, 0, m.Playback.PAUSED)],
)
def test_speaker_is_changed_by_hand(house, value, volume, playback):
    speaker = config.devices.Chromecast.KITCHEN
    house.do(em.Command(m.Devices(speaker), value))
    state = config.providers.chromecast.fetch_state(speaker)
    assert (state.volume, state.playback) == (volume, playback)


def test_ac_is_changed_by_hand(house):
    house.do(em.Command(m.Devices(config.devices.AC.BEDROOM), m.AcState(m.ON, m.AcMode.COOL, "low", temperature=75)))
    assert house.activity() == ["`BEDROOM` state: off → cool:low:75"]


def test_jobs_due_together_run_in_order(house, noted):
    for number in range(20):
        house.scheduler.now(_note, (noted, number))
    house.run_ready_jobs()
    assert noted == list(range(20))


def test_later_job_waits(house):
    house.scheduler.once(_fail, api.local_now() + timedelta(minutes=5), name="Later")
    house.run_ready_jobs()
    assert [job.name for job in house.waiting()] == ["Later"]


def test_waiting_jobs_are_soonest_first(house):
    for minutes, queue in ((9, m.Queue.ADHOC), (5, m.Queue.FETCH)):
        house.scheduler.once(_fail, api.local_now() + timedelta(minutes=minutes), name=queue, queue=queue)
    assert [job.name for job in house.waiting()] == [m.Queue.FETCH, m.Queue.ADHOC]


def test_job_runs_at_its_own_time(house, noted):
    due = api.local_now() + timedelta(minutes=5)
    house.scheduler.once(lambda: noted.append(api.local_now()), due)
    house.run_until(due + timedelta(hours=1))
    assert noted == [due]


def test_clock_never_moves_back(house):
    now = api.local_now()
    house.run_until(now - timedelta(minutes=5))
    assert api.local_now() == now


def test_job_leaves_no_log_context(house):
    ActiveTrigger.set(m.Trigger("mine", log_source=m.LogSource.SYSTEM))
    ActiveThread.set(uuid4())
    house.scheduler.now(lambda: None)
    house.run_ready_jobs()
    assert LogContext.active() == LogContext(ActiveTrigger.DEFAULT, None)


def test_failing_job_raises(house):
    house.scheduler.now(_fail)
    with pytest.raises(ValueError, match="broken"):
        house.run_ready_jobs()


def test_job_that_queues_itself_is_stopped(house):
    def again():
        house.scheduler.now(again)

    house.scheduler.now(again)
    with pytest.raises(RuntimeError, match="still going after"):
        house.run_ready_jobs()


def _arrive(house):
    for state in (INACTIVE, ACTIVE):
        house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, state))
        house.run_ready_jobs()


def test_rule_within_its_cooldown_raises(house):
    _arrive(house)
    with pytest.raises(RuntimeError, match="within its 10 second cooldown"):
        _arrive(house)


def test_rule_runs_again_after_its_cooldown(house):
    _arrive(house)
    house.commands()
    house.advance(timedelta(seconds=10))
    _arrive(house)
    assert ("LAMP", m.ON) in house.commands()


def test_rule_on_every_report_may_be_held_back(house):
    for temperature in (85, 86):
        house.do(status(config.devices.Sensor.FRONT, Attribute.TEMPERATURE, temperature))
        house.run_ready_jobs()
    assert [name for name, _ in house.commands()] == ["BEDROOM"]


def test_checking_a_held_rule_changes_nothing(house):
    for temperature in (70, 85, 70, 85):  # it runs at the first 85, then its cooldown holds it back
        house.do(status(config.devices.Sensor.PATIO, Attribute.TEMPERATURE, temperature))
        for state in (CLOSED, OPEN):
            house.do(status(config.devices.Sensor.PATIO, Attribute.CONTACT, state))
            house.run_ready_jobs()
    assert house.commands() == [("LAMP", m.ON)]


def test_paused_job_waits_until_released(house, noted):
    due = api.local_now() + timedelta(minutes=5)
    job = house.scheduler.once(_note, due, (noted, 1))
    house.scheduler.pause_job(job.id, True, m.Queue.ADHOC)
    assert house.waiting() == []
    house.run_ready_jobs()
    house.scheduler.pause_job(job.id, False, m.Queue.ADHOC)
    house.run_until(due)
    assert noted == [1]


def test_cancelled_job_never_runs(house, noted):
    job = house.scheduler.now(_note, (noted, 1))
    house.scheduler.cancel(job.id, m.Queue.ADHOC)
    house.run_ready_jobs()
    assert noted == []


def test_repeating_job_waits_for_its_next_time(at_start):
    at_start(lambda ctx: ctx.scheduler.cron(_fail, "* * * * *", id="often", name="Often"))
    with scenario_simulator(SCENARIOS) as house:
        house.run_ready_jobs()
        house.run_all_jobs()
        assert [job.name for job in house.waiting()] == ["Often"]


def test_plugins_own_queue_runs_its_jobs(at_start, noted):
    at_start(lambda ctx: ctx.scheduler.queue("mine", lane=m.Lane.DEVICES))
    with scenario_simulator(SCENARIOS) as house:
        house.scheduler.now(_note, (noted, 1), queue="mine")
        house.run_ready_jobs()
    assert noted == [1]


def test_device_call_during_a_report_is_caught(at_start):
    def lamp_on_at_any_report(ctx):
        lamp_on = em.Command(m.Devices(ctx.config.devices.Light.LAMP), m.ON)
        ctx.api.add_listener(lambda status: ctx.api.dispatch((lamp_on,)))

    at_start(lamp_on_at_any_report)
    with pytest.raises(AssertionError, match="LAMP"), scenario_simulator(SCENARIOS) as house:
        house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
