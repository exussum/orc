from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from orc_engine import cast
from orc_extras import travel
from orc_extras.travel import model as m
from orc_extras.travel import plugins
from orc_extras.travel.dal import sqlite as travel_sqlite
from orc_extras.travel.dal.drive import stub as drive_stub
from orc_extras.travel.dal.drive import tomtom
from orc_extras.travel.dal.flight import stub as flight_stub

import orc
from orc.kernel.declarations import Declarations
from tests.helpers import plugin_config, queued, texts

ARRIVE = datetime(2026, 1, 1, 12, tzinfo=UTC)


@pytest.fixture
def home_travel_job():
    return m.TravelJob("Home", "Home", ARRIVE, set())


@pytest.fixture
def flight_travel_job():
    return m.TravelJob("AA1", "", ARRIVE, set(), iata="AA1", airport="JFK")


@pytest.fixture
def travel_db():
    travel_sqlite.init_db()


def test_travel_declares_cfg_keys():
    builder = Declarations(plugin_configs=plugin_config(travel, "travel"))
    travel.declare(builder)
    assert builder.secrets == {"TOMTOM_KEY": cast.nonblank, "AERODATABOX_KEY": cast.nonblank}


def test_travel_cfg_loads(ctx):
    ctx.plugin_state = {}
    ctx.config.secrets.other = {"TOMTOM_KEY": "placeholder", "AERODATABOX_KEY": "placeholder"}
    ctx.config.plugin_configs = plugin_config(travel, "travel")
    travel.setup(ctx)
    rt = ctx.plugin_state[travel]
    assert rt.settings == m.Settings(
        drive_backend="orc_extras.travel.dal.drive.stub",
        flight_backend="orc_extras.travel.dal.flight.stub",
        tomtom_secret="TOMTOM_KEY",
        aerodatabox_secret="AERODATABOX_KEY",
        http_timeout=120,
    )
    assert rt.places == [m.Place("Home", "123 Main St, Springfield"), m.Place("Office", "500 Market St, Metropolis")]
    assert rt.extras == [m.Extra("Coffee", 10), m.Extra("Parking", 20)]
    assert rt.drive is drive_stub and rt.flight is flight_stub


@pytest.mark.parametrize(
    "path,func",
    [
        ("orc_extras.travel.dal.drive.tomtom", "drive_minutes"),
        ("orc_extras.travel.dal.drive.stub", "drive_minutes"),
        ("orc_extras.travel.dal.flight.aerodatabox", "arrival"),
        ("orc_extras.travel.dal.flight.stub", "arrival"),
    ],
)
def test_backends_resolve(path, func):
    assert callable(getattr(cast.module(path), func))


@pytest.mark.parametrize(("status", "kept"), [(400, False), (429, True), (503, True)])
def test_drive_evicts_geocode_only_on_bad_req(monkeypatch, travel_db, status, kept):
    travel_sqlite.insert_geocode("Dest", 1.0, 2.0)
    response = requests.Response()
    response.status_code = status
    monkeypatch.setattr(tomtom.requests, "get", lambda *a, **k: response)

    with pytest.raises(requests.HTTPError):
        tomtom.drive_minutes("key", "origin", "Dest", 5)

    assert (travel_sqlite.fetch_geocode("Dest") is not None) == kept


def test_lookup_regeocodes_after_eviction(monkeypatch, travel_db):
    travel_sqlite.insert_geocode("Dest", 0.0, 0.0)
    travel_sqlite.delete_geocode("Dest")
    get = MagicMock(return_value=MagicMock(**{"json.return_value": {"results": [{"position": {"lat": 40.7, "lon": -74.0}}]}}))
    monkeypatch.setattr(tomtom.requests, "get", get)

    assert tomtom._lookup("key", "Dest", 5) == (40.7, -74.0)
    get.assert_called_once()


@pytest.mark.parametrize(
    "value,expected",
    [
        ("AA657", True),
        ("BAW185", True),
        ("123 Main St, Springfield", False),
        ("11372", False),
        ("Home", False),
    ],
)
def test_is_flight(value, expected):
    assert plugins.is_flight(value) is expected


def test_from_submission_flight():
    job = m.TravelJob.from_submission(m.Submission(destination="JFK", arrive=ARRIVE, flight="AA1", extras=["Coffee"]))
    assert (job.summary, job.iata, job.airport, job.extras) == ("AA1", "AA1", "JFK", {"Coffee"})


def test_from_submission_destination():
    job = m.TravelJob.from_submission(m.Submission(destination="Home", arrive=ARRIVE, flight=None, extras=[]))
    assert (job.summary, job.destination, job.iata) == ("Home", "Home", None)


def test_from_submission_requires_arrive():
    with pytest.raises(ValueError, match="arrive is required"):
        m.TravelJob.from_submission(m.Submission(destination="Home", arrive=None, flight=None, extras=[]))


def test_from_submission_needs_dest_or_flight():
    with pytest.raises(ValueError, match="destination is required"):
        m.TravelJob.from_submission(m.Submission(destination=None, arrive=ARRIVE, flight=None, extras=[]))


def test_arrival_flight_uses_backend(flight_travel_job):
    assert plugins._arrival(_runtime([]), flight_travel_job, UTC) == m.Arrival(ARRIVE, "JFK", "1")


def test_evaluate_dest_scheds(ctx, home_travel_job):
    arrival, sched = plugins.evaluate(_with_runtime(ctx, _runtime([])), home_travel_job, UTC, ARRIVE - timedelta(hours=1))
    assert arrival == m.Arrival(ARRIVE, "Home", None)
    assert sched.leave_at == ARRIVE - timedelta(minutes=30)


def test_evaluate_dest_failure_bubbles_reason(ctx):
    _with_runtime(ctx, _runtime([])._replace(drive=SimpleNamespace(drive_minutes=_boom("route unavailable"))))
    job = m.TravelJob("Nowhere", "Nowhere", ARRIVE, set())
    with pytest.raises(ValueError, match="route unavailable"):
        plugins.evaluate(ctx, job, UTC, ARRIVE - timedelta(hours=1))


def test_evaluate_flight_same_day_checks_aviation(ctx, flight_travel_job):
    _with_runtime(ctx, _runtime([])._replace(flight=SimpleNamespace(arrival=_boom("no such flight"))))
    with pytest.raises(ValueError, match="no such flight"):
        plugins.evaluate(ctx, flight_travel_job, UTC, ARRIVE)


def test_evaluate_flight_future_date_skips_check(ctx, flight_travel_job):
    _with_runtime(ctx, _runtime([])._replace(flight=SimpleNamespace(arrival=_boom("should not be called"))))
    arrival, sched = plugins.evaluate(ctx, flight_travel_job, UTC, ARRIVE - timedelta(days=5))
    assert arrival is None
    assert sched.leave_at is None


def test_next_run_signals_leave_now_within_10min(home_travel_job):
    now = ARRIVE - timedelta(minutes=35)
    sched = plugins.next_run(_runtime([]), home_travel_job, now, m.Arrival(ARRIVE, "Home", None))
    assert sched == m.Schedule(ARRIVE - timedelta(minutes=30), None)


def test_next_run_marks_late_with_eta(home_travel_job):
    sched = plugins.next_run(_runtime([]), home_travel_job, ARRIVE, m.Arrival(ARRIVE, "Home", None))
    assert sched.late is True
    assert sched.leave_at == ARRIVE - timedelta(minutes=30)
    assert sched.eta == ARRIVE + timedelta(minutes=30)


def test_next_run_leave_includes_extras():
    job = m.TravelJob("Home", "Home", ARRIVE, {"Coffee"})
    sched = plugins.next_run(_runtime([m.Extra("Coffee", 10), m.Extra("Parking", 20)]), job, ARRIVE, m.Arrival(ARRIVE, "Home", None))
    assert sched.leave_at == ARRIVE - timedelta(minutes=40)


def test_next_run_leave_includes_buffer(home_travel_job):
    sched = plugins.next_run(_runtime([], buffer=10), home_travel_job, ARRIVE, m.Arrival(ARRIVE, "Home", None))
    assert sched.leave_at == ARRIVE - timedelta(minutes=40)


def test_next_run_waits_midnight_if_no_arrival(home_travel_job):
    sched = plugins.next_run(_runtime([]), home_travel_job, ARRIVE - timedelta(days=1), None)
    assert sched == m.Schedule(None, datetime(2026, 1, 1, tzinfo=UTC))


def test_next_run_steps_to_2h_before_leave(home_travel_job):
    sched = plugins.next_run(_runtime([]), home_travel_job, ARRIVE - timedelta(hours=3), m.Arrival(ARRIVE, "Home", None))
    assert sched.next_fire == ARRIVE - timedelta(minutes=30) - timedelta(hours=2)


def test_next_run_rechecks_10min_within_2h(home_travel_job):
    now = ARRIVE - timedelta(hours=1)
    sched = plugins.next_run(_runtime([]), home_travel_job, now, m.Arrival(ARRIVE, "Home", None))
    assert sched.next_fire == now + timedelta(minutes=10)


def test_flight_lookup_asks_local_date():
    from zoneinfo import ZoneInfo

    asked = []
    rt = _runtime([])._replace(
        flight=SimpleNamespace(arrival=lambda key, iata, when, airport, timeout: asked.append(when) or (when, "JFK", None))
    )
    job = m.TravelJob("AA1", "", datetime(2026, 1, 2, 1, tzinfo=UTC), set(), iata="AA1", airport="JFK")
    plugins._arrival(rt, job, ZoneInfo("America/New_York"))
    assert asked[0].date().isoformat() == "2026-01-01"


def test_run_job_keeps_trip_on_lookup_failure(ctx, monkeypatch, flight_travel_job):
    def failing(*a, **k):
        raise requests.ConnectionError("tomtom down")

    rt = _runtime([])._replace(flight=SimpleNamespace(arrival=failing))
    _with_runtime(ctx, rt)
    monkeypatch.setattr(orc.config, "settings", orc.config.settings._replace(tz=UTC))
    now = ARRIVE - timedelta(hours=3)
    ctx.api.local_now.side_effect = lambda: now
    plugins.run_job(flight_travel_job, ctx=ctx)
    assert len(texts(ctx)) == 1
    assert "Couldn't verify flight AA1" in texts(ctx)[0]
    [job] = queued(ctx)
    assert job.run_at == now + timedelta(minutes=10)


def test_run_job_syncs_arrive_to_verified_time(ctx, monkeypatch, flight_travel_job):
    verified = ARRIVE + timedelta(hours=10)
    rt = _runtime([])._replace(flight=SimpleNamespace(arrival=lambda *a, **k: (verified, "JFK", None)))
    monkeypatch.setattr(plugins, "_reschedule", lambda *a, **k: None)
    _with_runtime(ctx, rt)
    monkeypatch.setattr(orc.config, "settings", orc.config.settings._replace(tz=UTC))
    ctx.api.local_now.side_effect = lambda: ARRIVE - timedelta(hours=3)
    plugins.run_job(flight_travel_job, ctx=ctx)
    assert flight_travel_job.arrive == verified


def _with_runtime(ctx, rt):
    ctx.scheduler.queue(plugins.QUEUE, lane=orc.model.Lane.BACKGROUND, persist=True)  # setup() does this at boot
    ctx.plugin_state = {travel: rt}
    return ctx


def _runtime(extras, buffer=0):
    return m.Runtime(
        drive=drive_stub,
        flight=flight_stub,
        settings=m.Settings("d", "f", "T", "A", 120, buffer),
        extras=extras,
        places=[],
        origin="40.7,-74.0",
        tomtom_key="",
        aerodatabox_key="",
    )


def _boom(msg):
    def raiser(*args, **kwargs):
        raise RuntimeError(msg)

    return raiser
