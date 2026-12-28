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


def test_stub_reports_to_orc():
    kitchen, on_report = m.Device("leak-1", "KITCHEN", "Leak"), MagicMock()
    stub.report(m.Status(kitchen, "state", None, "alert", m.Source.EXTERNAL))
    assert stub.fetch_leak_states("", ["leak-1"], 1)["leak-1"]["state"] == {"state": "alert", "battery": 4}
    stub.connect("", MagicMock(), on_report, 1)
    ActiveTrigger.set(EVENT)
    stub.report(m.Status(kitchen, "state", None, "normal", m.Source.EXTERNAL))
    on_report.assert_called_once_with("leak-1", {"state": "normal"})
    assert ActiveTrigger.get() is EVENT
