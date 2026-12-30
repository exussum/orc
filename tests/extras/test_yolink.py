import json
import threading
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from orc_extras import yolink
from orc_extras.yolink import plugins
from orc_extras.yolink.dal import stub, yosmart
from orc_extras.yolink.dal.yosmart import report
from orc_extras.yolink.plugins import STATE_DRY, STATE_WET

import orc
from orc import model as m
from orc.kernel.declarations import build_registry
from orc.log import ActiveTrigger
from tests.harness import queued, render, run_job, texts

Leak = m.DeviceEnum("Leak", {"KITCHEN": "leak-1"}, module=__name__)
EMERGENCY, ATTENTION = m.Alarm.EMERGENCY, m.Alarm.ATTENTION


@pytest.fixture(autouse=True)
def leak_registry(harness_registry, monkeypatch):
    monkeypatch.setattr(orc.config, "registry", build_registry({}, {"Leak": Leak}))


@pytest.fixture(autouse=True)
def adapter(ctx, leak_registry):
    ctx.plugin_state[yolink] = {"connected": None}
    adapter = stub.YoLink(ctx, partial(plugins._on_connection, ctx))

    def receive(topic, payload):
        for status in adapter.decode(topic, json.loads(payload)):
            plugins._on_event(ctx, status)

    ctx.api.receive_mqtt.side_effect = receive
    ctx.api.device_states.side_effect = adapter.snapshot
    return adapter


def _kitchen_says(ctx, state):
    stub.report(ctx, m.Status(m.Device(Leak.KITCHEN.value, "KITCHEN", "Leak"), "state", None, state, m.Source.EXTERNAL))


def _alarms(ctx):
    return [call.args[0] for call in ctx.api.alert.call_args_list]


def _kitchen(ctx):
    (kitchen,) = plugins.leak_state(ctx)
    return kitchen.details


def test_yolink_declares_setup_and_secrets():
    declared = yolink.declare(None)
    assert yolink.setup in declared.setup
    assert set(declared.secrets) == {"YOLINK_ID", "YOLINK_SECRET"}


def test_restart_does_not_push_connection(ctx, monkeypatch):
    monkeypatch.setattr(ctx.config, "services", {yolink.Services: yolink.Services(stub)})
    ctx.plugin_state[yolink] = {"connected": False}
    yolink.setup(ctx)
    plugins._on_connection(ctx, True)
    (line,) = ctx.log.lines()
    assert not line.notified


def test_dry_start_only_says_connected(ctx, adapter):
    adapter.start()
    assert texts(ctx) == ["YoLink connected"]
    assert _kitchen(ctx) | {"last_change": None} == {
        "state": STATE_DRY,
        "connected": True,
        "online": True,
        "battery": 100,
        "interval": None,
        "last_change": None,
    }


@pytest.mark.parametrize("extra", [{}, {"battery": None}, {"battery": 0}])
def test_leak_alarms_whatever_else_it_says(ctx, extra):
    report(ctx, "leak-1", {"state": STATE_WET, **extra})
    assert _alarms(ctx) == [EMERGENCY]


def test_unknown_sensor_is_ignored(ctx):
    report(ctx, "leak-9", {"state": STATE_WET})
    yolink.test_alarm(ctx, "no-such-sensor")
    assert _alarms(ctx) == []


def test_battery_is_a_percentage(adapter):
    (battery,) = adapter.decode("yl-home/home/leak-1/report", {"data": {"battery": 1}})
    assert (battery.attribute, battery.old, battery.new) == ("battery", None, 25)


def test_new_battery_is_pushed_not_spoken(ctx):
    report(ctx, "leak-1", {"battery": 0})
    report(ctx, "leak-1", {"battery": 4})
    (line,) = ctx.log.lines()
    assert render(line.text) == "Battery restored on `KITCHEN` (HIGH)"
    assert line.notified
    assert _alarms(ctx) == []


def test_going_offline_is_only_logged(ctx):
    report(ctx, "leak-1", {"online": True})
    report(ctx, "leak-1", {"online": False})
    assert texts(ctx) == ["`KITCHEN` offline"]
    assert _alarms(ctx) == []


def test_cloud_drop_is_announced(ctx, adapter):
    adapter.start()
    plugins._on_connection(ctx, False)
    assert texts(ctx) == ["YoLink connected", "YoLink disconnected"]
    assert _alarms(ctx) == [ATTENTION, ATTENTION]


def test_later_logins_say_nothing(ctx, adapter):
    adapter.start()
    adapter.start()
    assert texts(ctx) == ["YoLink connected"]


def test_first_connection_is_not_pushed(ctx, adapter):
    adapter.start()
    plugins._on_connection(ctx, False)
    assert [line.notified for line in ctx.log.lines()] == [True, False]  # newest first


def _end_drill(ctx):
    (end,) = queued(ctx, plugins._end_test)
    run_job(end, ctx)


def test_drill_leaves_reading_alone(ctx):
    _kitchen_says(ctx, STATE_DRY)
    yolink.test_alarm(ctx, "KITCHEN")
    assert _kitchen(ctx)["state"] == STATE_DRY
    _end_drill(ctx)
    assert _alarms(ctx) == [EMERGENCY, ATTENTION]


def test_drill_never_clears_a_real_leak(ctx):
    yolink.test_alarm(ctx, "KITCHEN")
    _kitchen_says(ctx, STATE_WET)
    _end_drill(ctx)
    assert _alarms(ctx) == [EMERGENCY, EMERGENCY]


def test_senders_trigger_survives_a_leak_report(ctx):
    trigger = ActiveTrigger.set(m.Trigger("mine", log_source=m.LogSource.SYSTEM))
    _kitchen_says(ctx, STATE_WET)
    assert ActiveTrigger.get() is trigger


@pytest.fixture
def yosmart_says(monkeypatch):
    replies = {
        "Home.getDeviceList": {"devices": [{"deviceId": "leak-1", "token": "t"}]},
        "LeakSensor.getState": {"online": True, "state": {"state": STATE_WET, "battery": 4}},
        "Home.getGeneralInfo": {"id": "home"},
    }

    def post(url, json=None, **_):
        body = {"data": replies[json["method"]]} if json else {"access_token": "t"}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

    monkeypatch.setattr(orc.config, "secrets", m.Secrets(other={"YOLINK_ID": "id", "YOLINK_SECRET": "secret"}))
    monkeypatch.setattr(yosmart.requests, "post", post)
    monkeypatch.setattr(yosmart.mqtt, "Client", MagicMock())
    return replies


def _log_in(ctx):
    stop = threading.Event()
    stop.wait = lambda seconds: stop.set()
    yosmart._run(ctx, partial(plugins._on_connection, ctx), stop)


def test_wet_sensor_alarms_at_login(ctx, yosmart_says):
    _log_in(ctx)
    assert _alarms(ctx) == [EMERGENCY]


def test_failed_reading_is_survived(ctx, yosmart_says):
    yosmart_says["LeakSensor.getState"] = {}
    _log_in(ctx)
    yosmart.mqtt.Client.return_value.loop_start.assert_called_once_with()


def test_third_drop_in_a_minute_counts(ctx, yosmart_says):
    yosmart.connect("token", ctx, partial(plugins._on_connection, ctx), timeout=1)
    client = yosmart.mqtt.Client.return_value
    client.on_connect(client, None, None, 0)
    for connected in (True, True, False):
        client.on_disconnect(client, None)
        assert _kitchen(ctx)["connected"] is connected


def test_cloud_leak_report_alarms(ctx, yosmart_says):
    yosmart.connect("token", ctx, partial(plugins._on_connection, ctx), timeout=1)
    client = yosmart.mqtt.Client.return_value
    payload = json.dumps({"data": {"state": STATE_WET}}).encode()
    client.on_message(client, None, SimpleNamespace(topic="yl-home/home/leak-1/report", payload=payload))
    assert _alarms(ctx) == [EMERGENCY]
