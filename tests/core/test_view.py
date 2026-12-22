import re
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
import time_machine
from flask import Flask
from orc_engine import model as em
from orc_queue import Job

import orc
from orc import api, config
from orc import model as m
from orc.interfaces.runner import _build_flask
from orc.interfaces.web import bp, group_log, start_request
from orc.log import ActiveThread, ActiveTrigger
from tests.harness import Chromecast, Light, render, run_job

MAC = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.5; rv:130.0) Gecko/20100101 Firefox/130.0"}
ANDROID = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/128.0 Mobile Safari/537.36"}


@pytest.fixture
def config_rooms(monkeypatch):
    def install(payload):
        monkeypatch.setattr(config, "rooms", payload)

    return install


@pytest.fixture
def theme_change():
    with patch.object(api, "apply_theme_change") as apply_change:
        yield apply_change


@pytest.fixture
def duration_lookup():
    with patch("orc.api.duration_stats", return_value={}) as stats:
        yield stats


@pytest.fixture
def flask_client(ctx):
    app = Flask(__name__, template_folder="../../src/orc/templates")
    app.before_request(start_request)
    app.register_blueprint(bp)
    app.orc = ctx
    with app.test_client() as c:
        yield c


@pytest.mark.parametrize(
    ("host", "title"),
    [("orc.test", "Orc"), ("orc.test:8000", "Orc"), ("orc.example", "Orc Remote")],
    ids=["internal", "internal-port", "remote"],
)
def test_manifest_titles_remote_host(flask_client, host, title):
    manifest = flask_client.get("/manifest.json", headers={"Host": host}).json
    assert (manifest["name"], manifest["short_name"]) == (title, title)


def test_console_plugin(flask_client, ctx):
    plugin = m.CallablePlugin(name="do-thing", module=m, func=lambda ctx, device, trigger, source: None)
    with (
        patch.object(config, "plugins", (plugin,)),
        patch("orc.plugins.execute_plugin") as exec_plugin,
    ):
        response = flask_client.get("/api/run/do-thing")
    assert response.status_code == 200
    exec_plugin.assert_called_once_with(ctx, plugin, None)


def test_console_sched_routine(flask_client, command_dispatch):
    rule = _routine("r", "", em.Command(m.Devices(Light.KITCHEN), m.OFF, tag=em.Always()))
    with patch.object(config, "schedule_routines", {"r": rule}):
        flask_client.get("/api/run/r")
    command_dispatch.assert_called_once_with(api.squish((em.Command(m.Devices(Light.KITCHEN), m.OFF, tag=em.Always()),)), force=True)


def test_console_ad_hoc(flask_client, config_ad_hoc, command_dispatch):
    reset = _routine("reset", "", em.Command(m.Devices(Light.KITCHEN), m.OFF))
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),))
    with config_ad_hoc({"r": action}, reset_config=reset):
        flask_client.get("/api/run/r")
    command_dispatch.assert_called_once_with((*reset.commands, *action.commands), force=True)


def test_console_ad_hoc_no_reset(flask_client, config_ad_hoc, command_dispatch):
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), reset=False)
    with config_ad_hoc({"r": action}):
        flask_client.get("/api/run/r")
    command_dispatch.assert_called_once_with(api.squish(action.commands), force=True)


def test_delayed_ad_hoc_nests_under_queued_entry(flask_client, ctx, config_ad_hoc, command_dispatch):
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), name="r", reset=False, delay=timedelta(minutes=7))
    with config_ad_hoc({"r": action}), time_machine.travel(api.local_now(), tick=False) as frozen:
        flask_client.get("/api/run/r")
        [job] = ctx.scheduler.jobs(m.Queue.ADHOC)
        frozen.shift(timedelta(minutes=7))
        run_job(job)
    [queued] = group_log(api.context().log.lines())
    assert [render(child.text) for child in queued.children] == ["Running `r`"]
    command_dispatch.assert_called_once_with(action.commands, force=True)


def test_console_ad_hoc_snap_skipped_for_web(flask_client, ctx, config_ad_hoc, command_dispatch, light_capture):
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), snapshot=timedelta(hours=3))
    reset = _routine("reset", "", em.Command(m.Devices(Light.KITCHEN), m.OFF))
    with config_ad_hoc({"r": action}, reset_config=reset):
        flask_client.get("/api/run/r")
    assert api.ORC_SYSTEM_SNAPSHOT not in ctx.engine.snapshots()
    light_capture.assert_not_called()
    command_dispatch.assert_called_once_with((*reset.commands, *action.commands), force=True)


def test_console_unknown_returns_404(flask_client, config_ad_hoc):
    with config_ad_hoc({}):
        response = flask_client.get("/api/run/nope")
    assert response.status_code == 404


def test_room_on(flask_client, config_rooms, command_dispatch):
    config_rooms({"Living Room": _room(em.Command(m.Devices(Light.KITCHEN), m.ON))})
    flask_client.get("/api/room/Living Room?state=on")
    command_dispatch.assert_called_once_with(api.squish((em.Command(m.Devices(Light.KITCHEN), m.ON),)), force=True)


def test_room_off_turns_all_off(flask_client, config_rooms, command_dispatch):
    config_rooms({"Living Room": _room(em.Command(m.Devices(Light.KITCHEN), m.ON))})
    flask_client.get("/api/room/Living Room?state=off")
    (cmds,), _ = command_dispatch.call_args
    assert all(c.value == m.OFF for c in cmds)


def test_room_follow(flask_client, config_rooms, command_dispatch):
    config_rooms(
        {
            "Living Room": _room(em.Command(m.Devices(Light.KITCHEN), m.ON)),
            "Bedroom": _room(em.Command(m.Devices(Light.DEN), m.ON)),
        }
    )
    flask_client.get("/api/room/Living Room?state=follow")
    expected = (
        em.Command(m.Devices(Light.KITCHEN), m.OFF),
        em.Command(m.Devices(Light.DEN), m.OFF),
        em.Command(m.Devices(Light.KITCHEN), m.ON),
    )
    command_dispatch.assert_called_once_with(expected, force=True)


def test_room_unknown_state_returns_400(flask_client, config_rooms):
    config_rooms({"Living Room": ()})
    response = flask_client.get("/api/room/Living Room?state=bogus")
    assert (response.status_code, response.get_json()) == (400, {"error": "Unknown room state: bogus"})


def test_room_unknown_id_returns_404(flask_client, config_rooms, command_dispatch):
    config_rooms({})
    response = flask_client.get("/api/room/nope?state=on")
    assert response.status_code == 404
    command_dispatch.assert_not_called()


def test_set_theme_clear_passes_none_dates(flask_client, ctx, theme_change):
    flask_client.post("/api/schedule/theme", data={"theme": ""})
    theme_change.assert_called_once_with("", None, None)


def test_set_theme_set_parses_dates(flask_client, ctx, theme_change):
    theme = next(iter(orc.config.themes))
    flask_client.post("/api/schedule/theme", data={"theme": theme, "start": "2100-01-01", "end": "2100-01-10"})
    theme_change.assert_called_once_with(theme, date(2100, 1, 1), date(2100, 1, 10))


def test_set_theme_rejects_unknown_theme(flask_client, ctx, theme_change):
    response = flask_client.post("/api/schedule/theme", data={"theme": "vacation", "start": "2100-01-01", "end": "2100-01-10"})
    assert response.status_code == 404
    theme_change.assert_not_called()


@pytest.mark.parametrize(
    ("start", "end"),
    [("", "2100-01-10"), ("2100-01-01", ""), ("nope", "2100-01-10"), ("2100-01-11", "2100-01-10")],
)
def test_set_theme_rejects_bad_dates(flask_client, ctx, theme_change, start, end):
    theme = next(iter(orc.config.themes))
    response = flask_client.post("/api/schedule/theme", data={"theme": theme, "start": start, "end": end})
    assert response.status_code == 400
    theme_change.assert_not_called()


def test_durations_returns_stats(flask_client, duration_lookup):
    duration_lookup.return_value = {"TV Lights": (4, 3.0), "Reset": (2, 0.5)}
    with patch("orc.api.action_delays", return_value={}):
        response = flask_client.get("/api/durations")
    assert response.status_code == 200
    assert response.get_json() == {
        "TV Lights": {"avg": 3.0, "samples": 4, "delay": "0:00:00"},
        "Reset": {"avg": 0.5, "samples": 2, "delay": "0:00:00"},
    }


def test_durations_list_unrun_delayed_action(flask_client, config_ad_hoc, duration_lookup):
    dog = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), name="Dog", delay=timedelta(minutes=6))
    with config_ad_hoc({"AD_HOC_DOG": dog}):
        response = flask_client.get("/api/durations")
    assert response.get_json() == {"AD_HOC_DOG": {"avg": 0.0, "samples": 0, "delay": "0:06:00"}}


def test_actions_lists_arrow_callables(flask_client, config_ad_hoc, config_rooms, duration_lookup):
    dog = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), name="Dog", delay=timedelta(minutes=6))
    config_rooms({"Living Room": _room(em.Command(m.Devices(Light.KITCHEN), m.ON))})
    duration_lookup.return_value = {"Living Room": (4, 3.0)}
    with config_ad_hoc({"AD_HOC_DOG": dog}):
        response = flask_client.get("/api/actions")
    assert response.status_code == 200
    body = response.get_json()
    assert body["rooms"] == {"Living Room": {"avg": 3.0, "samples": 4, "delay": "0:00:00"}}
    assert body["routines"]["AD_HOC_DOG"] == {"name": "Dog", "avg": 0.0, "samples": 0, "delay": "0:06:00"}
    assert "people" in body and "plugins" in body


@pytest.mark.parametrize(("disable", "marked"), [(False, True), (True, False)], ids=["queued", "skipped"])
def test_scene_page_marks_queued_run(flask_client, ctx, config_ad_hoc, disable, marked):
    run_at = datetime(2026, 1, 5, 16, 12, tzinfo=config.settings.tz)
    dog = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), name="Dog", delay=timedelta(minutes=6), section="scene")
    ctx.scheduler.once(_noop, run_at, id="AD_HOC_DOG", queue=m.Queue.ADHOC)
    if disable:
        ctx.scheduler.pause_job("AD_HOC_DOG", True, m.Queue.ADHOC)
    with config_ad_hoc({"AD_HOC_DOG": dog}):
        body = flask_client.get("/").get_data(as_text=True)
    assert (f'data-queued-until="{run_at.isoformat()}"' in body) is marked


def _noop() -> None:
    pass


@pytest.mark.parametrize("paused", [True, False])
def test_pause_sets_absolute_state(flask_client, ctx, paused):
    ctx.scheduler.once(_noop, datetime(2100, 1, 1, tzinfo=UTC), id="iot-x", queue=m.Queue.IOT)
    flask_client.get(f"/api/schedule/iot/iot-x/pause?paused={int(paused)}")
    [job] = ctx.scheduler.jobs(m.Queue.IOT)
    assert job.disable is paused


@pytest.mark.parametrize(("paused", "text"), [(True, "Paused"), (False, "Unpaused")])
def test_pause_logs_change(flask_client, ctx, paused, text):
    ctx.scheduler.once(_noop, datetime(2100, 1, 1, tzinfo=UTC), id="iot-x", name="Up", queue=m.Queue.IOT)
    flask_client.get(f"/api/schedule/iot/iot-x/pause?paused={int(paused)}")
    [line] = api.context().log.lines()
    assert render(line.text).startswith(f"{text}: `Up` (")


def test_pause_unknown_job_returns_404(flask_client):
    response = flask_client.get("/api/schedule/iot/nope/pause?paused=1")
    assert response.status_code == 404


def test_dev_missing_state_returns_400(flask_client):
    response = flask_client.get("/api/device/Light/nope")
    assert (response.status_code, response.get_json()) == (400, {"error": "Missing state"})


def test_checkin_unknown_person_returns_404(flask_client):
    response = flask_client.get("/api/presence/nobody/checkin")
    assert (response.status_code, response.get_json()) == (404, {"error": "Unknown person: nobody"})


def test_dev_unknown_returns_404(flask_client):
    response = flask_client.get("/api/device/Light/nope?state=on")
    assert response.status_code == 404


def test_dev_kind_picks_handler(flask_client):
    from orc.dal.chromecast import stub as chromecast_stub

    with patch.object(config.providers.broker, "command") as command:
        response = flask_client.get("/api/device/Chromecast/KITCHEN?state=35")
    assert response.status_code == 200
    assert chromecast_stub._volumes == {Chromecast.KITCHEN: 35}
    command.assert_not_called()


def test_devices_batch_one_row_one_dispatch(flask_client, command_dispatch):
    body = {"devices": [{"kind": "Light", "name": "KITCHEN", "state": "on"}, {"kind": "Light", "name": "DEN", "state": "on"}]}
    assert flask_client.post("/api/devices", json=body).status_code == 200
    [row] = group_log(api.context().log.lines())
    assert len([row.head, *row.children]) == 2
    (commands,), _ = command_dispatch.call_args
    assert len(commands) == 2


def test_devices_batch_bad_entry_sends_nothing(flask_client, command_dispatch):
    body = {"devices": [{"kind": "Light", "name": "b", "state": "on"}, {"kind": "Light", "name": "nope", "state": "on"}]}
    assert flask_client.post("/api/devices", json=body).status_code == 404
    command_dispatch.assert_not_called()


def test_devices_batch_malformed_returns_400(flask_client):
    assert flask_client.post("/api/devices", json={"devices": [{"kind": "Light"}]}).status_code == 400


def test_dev_page_dry_leaves_fan_unsaid(flask_client, command_dispatch):
    flask_client.get("/api/device/AC/BEDROOM?state=ac:dry::75")
    (commands,), _ = command_dispatch.call_args
    (command,) = commands
    assert command.value.fan_mode is None


@pytest.mark.parametrize(
    "kwargs, present, present_badges, absent_badges",
    [
        ({"trigger": em.Always()}, (), (), (b"orc-btn-muted orc-runner", "👤".encode(), "⏩".encode())),
        ({"trigger": m.Present("me")}, (), (b"orc-btn-muted orc-runner", "👤".encode()), ()),
        ({"trigger": m.Present("me")}, ("me",), (), (b"orc-btn-muted orc-runner",)),
        ({"trigger": m.Anyone()}, ("me",), (), (b"orc-btn-muted orc-runner",)),
        ({"trigger": m.Anyone()}, (), (b"orc-btn-muted orc-runner",), ()),
        ({"trigger": m.Weather(m.WeatherCondition.SUNNY)}, (), ("🌤".encode(),), ()),
        ({"skip_replay": True}, (), ("⏩".encode(),), ()),
    ],
    ids=["system", "me_absent", "me_present", "anyone_present", "anyone_absent", "weather", "skip_replay"],
)
def test_sched_badges(flask_client, kwargs, present, present_badges, absent_badges):
    response = _get_schedule(flask_client, [_fake_iot_job(**kwargs)], present_names=present)
    for badge in present_badges:
        assert badge in response.data
    for badge in absent_badges:
        assert badge not in response.data


def test_log_page_bells_line_and_parent(flask_client):
    ActiveTrigger.set(m.Trigger("bell", log_source=m.LogSource.SYSTEM))
    with ActiveThread.open():
        api.context().log.write(m.Text.literal("Walk in"))
        api.context().log.write(m.Text.literal("Nobody home"), notification=m.Notification(("entrance",)))
    html = flask_client.get("/log/").get_data(as_text=True)
    assert html.count("🔔") == 2


def test_log_page_links_line_before_action(flask_client):
    api.context().log.write(m.Text.literal("Standup"), link="/api/calendar/choose/?title=a")
    html = flask_client.get("/log/").get_data(as_text=True)
    assert (
        '<a href="/api/calendar/choose/?title=a">🔗</a>\n                            <div class="orc-log-action truncate min-w-0">Standup'
        in html
    )


def test_system_page_adds_dewpoint_to_sensors(flask_client):
    status = m.DeviceStatus(name="living room sensor", details={"temperature": 77, "humidity": "60"})
    with patch.object(api, "capture_sensors", return_value=[status]):
        html = flask_client.get("/system/").get_data(as_text=True)
    assert "dewpoint" in html and "62.0" in html


@pytest.mark.time_machine(datetime(2026, 1, 5, 12, tzinfo=config.settings.tz), tick=False)
def test_system_page_logs_holiday_failure(flask_client):
    api.context().log.clear()
    with patch.object(config.providers.holiday, "market_holiday", side_effect=ConnectionError("down")):
        assert flask_client.get("/system/").status_code == 200
    lines = api.context().log.lines()
    assert lines and all(
        render(line.text).startswith("Market holiday check failed") and line.source is m.LogSource.SYSTEM for line in lines
    )


def test_system_page_lists_each_light(flask_client):
    response = flask_client.get("/system/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert all(f">{light.name}</td>" in html for light in config.devices.Light)


def test_push_open_mac_sends_meet_to_chrome(flask_client):
    response = flask_client.get("/api/push/open", query_string={"url": "https://meet.google.com/abc?x=1"}, headers=MAC)
    assert response.status_code == 302
    assert response.headers["Location"] == "orc-chrome://meet.google.com/abc?x=1"


def test_push_open_elsewhere_redirects_to_meet(flask_client):
    response = flask_client.get("/api/push/open", query_string={"url": "https://meet.google.com/abc"}, headers=ANDROID)
    assert response.status_code == 302
    assert response.headers["Location"] == "https://meet.google.com/abc"


def test_alert_mp4_redirects_to_media(flask_client):
    with patch.object(api, "alert_video", return_value="http://orc.test/media/alert-x.mp4") as video:
        response = flask_client.get("/api/alert.mp4", query_string={"text": "Leak"})
    video.assert_called_once_with("Leak")
    assert response.status_code == 302
    assert response.headers["Location"] == "http://orc.test/media/alert-x.mp4"


@pytest.mark.parametrize("url", ["https://us02web.zoom.us/j/123", "https://teams.microsoft.com/l/meetup-join/abc"])
@pytest.mark.parametrize("headers", [MAC, ANDROID])
def test_push_open_redirects_zoom_and_teams(flask_client, url, headers):
    response = flask_client.get("/api/push/open", query_string={"url": url}, headers=headers)
    assert response.status_code == 302
    assert response.headers["Location"] == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://evil.example/",
        "https://meet.google.com.evil.example/abc",
        "https://evilzoom.us/j/1",
        "https://evil.example/?u=https://meet.google.com/abc",
    ],
)
def test_push_open_rejects_non_meeting_links(flask_client, url):
    response = flask_client.get("/api/push/open", query_string={"url": url}, headers=MAC)
    assert response.status_code == 400


def _routine(name, when, *commands, skip_replay=False):
    steps = tuple(em.Step(c.tag or em.And(), c) for c in commands)
    tags = frozenset({m.SKIP_REPLAY_TAG}) if skip_replay else frozenset()
    return em.Rule(steps, name=name, tags=tags)


def _room(*commands):
    return em.Action(commands)


def _fake_iot_job(name="job", trigger=None, run_date=None, skip_replay=False):
    run_date = run_date or datetime(2100, 1, 1)
    rule = _routine(name, "", em.Command(m.Devices(MagicMock()), "on", tag=trigger or em.Always()), skip_replay=skip_replay)
    return Job(run_date, None, print, m.IotJob(rule, name), id=name, name=name)


def _get_schedule(flask_client, jobs, present_names=()):
    with patch.multiple(
        api,
        fetch_jobs=MagicMock(return_value=jobs),
        current_theme_override=MagicMock(return_value=None),
        present_names=MagicMock(return_value=set(present_names)),
        fetch_durations=MagicMock(return_value={}),
    ):
        return flask_client.get("/schedule/")


def test_sched_without_jobs_says_so(flask_client):
    assert b"No scheduled events." in _get_schedule(flask_client, []).data


def test_system_page_lists_core_plugins(flask_client):
    html = flask_client.get("/system/").get_data(as_text=True)
    assert 'data-id="Enable Notifications" data-name="Enable Notifications" data-duration="0" data-delay="0:00:00" data-no-func' in html


def test_system_jobs_show_date_once_with_run(flask_client):
    day = datetime(2030, 1, 2, tzinfo=config.settings.tz)
    rows = [
        (day.replace(hour=1), "a", "First", "", True),
        (day.replace(hour=2), "b", "Second", "", True),
        (day.replace(day=3), "c", "Third", "", False),
    ]
    with patch("orc.interfaces.web._scheduled_queues", return_value=[("adhoc", None, rows)]):
        html = flask_client.get("/system/").get_data(as_text=True)
    assert html.count("Wednesday, January 2") == 1 and html.count("Thursday, January 3") == 1
    assert f'class="orc-btn orc-job-run w-8 h-8 p-0" data-queue="{m.Queue.ADHOC}" data-id="b"' in html
    assert html.count('class="orc-enable sr-only peer"') == 3 and 'data-id="a" data-name="First" checked' in html
    assert 'data-id="c" data-name="Third" checked' not in html


def test_run_job_queues_copy_now(flask_client):
    with patch.object(api, "run_job_now", return_value=True) as run:
        assert flask_client.get("/api/schedule/adhoc/b/run").status_code == 200
    (id, queue, trigger), _ = run.call_args
    assert (id, queue, trigger.log_source) == ("b", "adhoc", m.LogSource.MANUAL)


def test_run_unknown_job_404(flask_client):
    with patch.object(api, "run_job_now", return_value=False):
        assert flask_client.get("/api/schedule/adhoc/nope/run").status_code == 404


def test_request_resets_stale_trigger(flask_client, ctx):
    ActiveTrigger.set(m.Trigger("stale", log_source=m.LogSource.SYSTEM))
    with patch.object(api, "alert"):
        assert flask_client.post("/api/announce", data={"text": "hi"}).status_code == 200
    [line] = ctx.log.lines()
    assert line.source is m.LogSource.MANUAL


def _line(text, second, *, source=m.LogSource.MANUAL, thread=None, attrs=()):
    return m.Line(datetime(2026, 1, 5, 12, 0, second, tzinfo=config.settings.tz), m.Text.literal(text), source, thread, frozenset(attrs))


T1, T2 = UUID(int=1), UUID(int=2)
COLLAPSE = (m.Collapse(),)


def _page_rows(flask_client, lines):
    with patch.object(api.context().log, "lines", return_value=lines):
        html = flask_client.get("/log/").get_data(as_text=True)
    return [
        (re.findall(r"orc-log-action[^>]*>([^<]*)<", body)[0], " data-skipped" in attrs, "🔔" in body)
        for attrs, body in re.findall(r"<tr([^>]*)>(.*?)</tr>", html, re.S)
        if "hidden" not in attrs and "<th" not in body
    ]


def test_group_thread_under_oldest_header():
    lines = [_line("c", 3, thread=T1), _line("b", 2, thread=T1), _line("a", 1, thread=T1)]
    rows = group_log(lines)
    assert [(render(r.head.text), [render(c.text) for c in r.children]) for r in rows] == [("a", ["b", "c"])]


def test_group_thread_sits_at_oldest_line():
    lines = [_line("x", 4), _line("c", 3, thread=T1), _line("s", 2), _line("a", 1, thread=T1)]
    rows = group_log(lines)
    assert [(render(r.head.text), [render(c.text) for c in r.children]) for r in rows] == [("x", []), ("s", []), ("a", ["c"])]


def test_group_separate_threads_stay_apart():
    lines = [_line("b2", 4, thread=T2), _line("b1", 3, thread=T1), _line("a2", 2, thread=T2), _line("a1", 1, thread=T1)]
    rows = group_log(lines)
    assert [(render(r.head.text), [render(c.text) for c in r.children]) for r in rows] == [("a2", ["b2"]), ("a1", ["b1"])]


def test_group_skipped_head_flagged(flask_client):
    lines = [_line("b", 2, thread=T1), _line("a", 1, thread=T1, attrs=(m.Skipped("quiet"),))]
    [row] = group_log(lines)
    assert (row.head.skipped is not None, [c.skipped is not None for c in row.children]) == (True, [False])
    assert _page_rows(flask_client, lines) == [("a", False, False)]


def test_group_skipped_children_hideable(flask_client):
    lines = [_line("b", 2, thread=T1, attrs=(m.Skipped("quiet"),)), _line("a", 1, thread=T1)]
    [row] = group_log(lines)
    assert (row.head.skipped is not None, [c.skipped is not None for c in row.children]) == (False, [True])
    assert _page_rows(flask_client, lines) == [("a", True, False)]


def test_group_thread_kept_when_child_shows(flask_client):
    lines = [
        _line("c", 3, thread=T1, attrs=(m.Skipped("quiet"),)),
        _line("b", 2, thread=T1),
        _line("a", 1, thread=T1, attrs=(m.Skipped("quiet"),)),
    ]
    assert _page_rows(flask_client, lines) == [("a", False, False)]


def test_group_skipped_standalone_hideable(flask_client):
    lines = [_line("b", 2), _line("a", 1, attrs=(m.Skipped("quiet"),))]
    assert _page_rows(flask_client, lines) == [("b", False, False), ("a", True, False)]


def test_group_rolls_up_collapse_run():
    lines = [_line("c", 6, attrs=COLLAPSE), _line("b", 3, attrs=COLLAPSE), _line("a", 0, attrs=COLLAPSE)]
    rows = group_log(lines)
    assert [(render(r.head.text), [render(c.text) for c in r.children]) for r in rows] == [("3 devices changed", ["a", "b", "c"])]


def test_group_rollup_head_is_summary_on_page(flask_client):
    lines = [_line("b", 3, attrs=COLLAPSE), _line("a", 0, attrs=COLLAPSE)]
    assert _page_rows(flask_client, lines) == [("2 devices changed", False, False)]


def test_group_rollup_breaks_past_window():
    lines = [_line("c", 9, attrs=COLLAPSE), _line("a", 0, attrs=COLLAPSE)]
    assert [render(r.head.text) for r in group_log(lines)] == ["c", "a"]


def test_group_rollup_breaks_on_source():
    lines = [
        _line("b", 1, source=m.LogSource.PLUGIN, attrs=COLLAPSE),
        _line("a", 0, source=m.LogSource.MANUAL, attrs=COLLAPSE),
    ]
    assert [render(r.head.text) for r in group_log(lines)] == ["b", "a"]


def test_group_no_rollup_without_collapse():
    lines = [_line("b", 1), _line("a", 0)]
    assert [(render(r.head.text), r.children) for r in group_log(lines)] == [("b", ()), ("a", ())]


def test_group_thread_lines_never_roll_up():
    lines = [_line("b", 1, attrs=COLLAPSE), _line("a", 0, thread=T1, attrs=COLLAPSE)]
    assert [(render(r.head.text), [render(c.text) for c in r.children]) for r in group_log(lines)] == [("b", []), ("a", [])]


def test_group_notified_from_child(flask_client):
    lines = [_line("b", 2, thread=T1, attrs=(m.Notified(),)), _line("a", 1, thread=T1)]
    assert _page_rows(flask_client, lines) == [("a", False, True)]


def test_request_starts_without_thread(ctx):
    app = _build_flask(ctx)
    app.add_url_rule("/probe", "probe", lambda: {"clear": ActiveThread.get() is None})
    ActiveThread.set(UUID(int=1))
    assert app.test_client().get("/probe").get_json() == {"clear": True}
