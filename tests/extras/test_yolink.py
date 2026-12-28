from unittest.mock import MagicMock

import pytest
from orc_extras import yolink
from orc_extras.yolink.dal import stub

import orc
from orc import model as m
from orc.kernel.declarations import Declarations
from orc.log import ActiveTrigger

Leak = m.DeviceEnum("Leak", {"KITCHEN": "leak-1"}, module=__name__)
EVENT = m.Broker("leak-1", origin="yolink", log_source=m.LogSource.PLUGIN)


@pytest.fixture(autouse=True)
def reset_stub():
    stub.reset()


@pytest.fixture(autouse=True)
def leak_registry(harness_registry, monkeypatch):
    monkeypatch.setattr(orc.config, "registry", Declarations().build({"Leak": Leak}))


def test_yolink_declares_setup_and_secrets():
    builder = Declarations()
    yolink.declare(builder)
    assert yolink.setup in builder.setup_hooks
    assert set(builder.secrets) == {"YOLINK_ID", "YOLINK_SECRET"}


def test_simulate_unknown_sensor_returns_false(ctx):
    ctx.plugin_state = {yolink: yolink.plugins.states_for(())}
    assert yolink.plugins.simulate_transition(ctx, "no-such-sensor", MagicMock()) is False


@pytest.mark.parametrize(("data", "battery"), [({"state": "alert"}, None), ({"state": "alert", "battery": 4}, m.BatteryLevel.HIGH)])
def test_report_applies_with_or_without_battery(ctx, data, battery):
    device = MagicMock(value="leak-1", label="Kitchen")
    ctx.plugin_state = {yolink: yolink.plugins.states_for((device,))}
    on_transition = MagicMock()
    ActiveTrigger.set(EVENT)
    yolink.plugins._on_report(ctx, on_transition, "leak-1", data)
    on_transition.assert_any_call("Kitchen", "leak", None, "alert")
    assert ActiveTrigger.get().name == "Kitchen"
    assert ctx.plugin_state[yolink].sensors.get("leak-1").battery is battery


@pytest.fixture
def leak_reports():
    """What orc hears from the leak sensors, as (device id, data)."""
    reports = []
    stub.connect("token", on_connection=lambda up: None, on_report=lambda id, data: reports.append((id, data)), timeout=1)
    return reports


def _kitchen_says(state):
    stub.report(m.Status(m.Device(Leak.KITCHEN.value, "KITCHEN", "Leak"), "state", None, state, m.Source.EXTERNAL))


def test_stub_sensor_tells_orc_what_it_says(leak_reports):
    _kitchen_says("alert")
    assert leak_reports == [("leak-1", {"state": "alert"})]


def test_stub_sensor_is_found_as_it_was_left():
    _kitchen_says("alert")
    found = stub.fetch_leak_states("token", ["leak-1"], timeout=1)
    assert found == {"leak-1": {"online": True, "state": {"state": "alert", "battery": 4}}}


def test_senders_trigger_survives_a_leak_report(leak_reports):
    trigger = ActiveTrigger.set(m.Trigger("mine", log_source=m.LogSource.SYSTEM))
    _kitchen_says("alert")
    assert ActiveTrigger.get() is trigger
