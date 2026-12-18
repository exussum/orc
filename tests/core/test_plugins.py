from unittest.mock import patch

import pytest
from harness import Light

from orc import api, config
from orc import model as m
from orc.dal import broker
from orc.dal.mqtt import hubitat
from orc.log import ActiveTrigger
from orc.plugins import battery, buttons


@pytest.fixture
def log_call(ctx):
    with patch.object(ctx.log, "write") as write:
        yield write


@pytest.fixture
def action_run():
    with patch.object(api, "run_action") as run:
        yield run


class TestButtons:
    @staticmethod
    def _wire(ctx, remotes):
        with patch.object(config, "remotes", remotes):
            return _capture("add_status_listener", lambda: buttons.setup(ctx))

    @staticmethod
    def _held(device_id, button=1):
        return m.Status(_remote(device_id), "held", None, button, hubitat.HubitatSource.HUBITAT)

    def test_mapped_event_queued_not_run_inline(self, ctx, action_run):
        on_button = self._wire(ctx, (m.Remote(Light.KITCHEN, 1, "held", "TV Lights"),))
        with patch.object(ctx.scheduler, "now") as now:
            ActiveTrigger.set(TRIGGER)
            on_button(self._held(Light.KITCHEN.value))
        action_run.assert_not_called()
        func, payload = now.call_args[0]
        assert payload == ("TV Lights", m.Button(str(Light.KITCHEN.value), id=TRIGGER.id, log_source=m.LogSource.EXTERNAL))
        assert now.call_args[1]["queue"] == m.Queue.ADHOC
        action_run.return_value = True
        func(payload, ctx=ctx)
        action_run.assert_called_once_with("TV Lights")

    def test_unmapped_event_ignored(self, ctx, action_run):
        on_button = self._wire(ctx, (m.Remote(Light.KITCHEN, 1, "held", "TV Lights"),))
        with patch.object(ctx.scheduler, "now") as now:
            on_button(self._held("99"))
            on_button(self._held(Light.KITCHEN.value, 2))
            on_button(m.Status(_remote(Light.KITCHEN.value), "pushed", None, 1, hubitat.HubitatSource.HUBITAT))
            on_button(m.Status(_remote(Light.KITCHEN.value), "switch", "off", "on", hubitat.HubitatSource.HUBITAT))
        now.assert_not_called()
        action_run.assert_not_called()

    def test_unknown_action_logs(self, ctx, action_run, log_call):
        action_run.return_value = False
        with patch.object(api, "alert"):
            buttons._run_button(("No Such Routine", m.Button("1", log_source=m.LogSource.EXTERNAL)), ctx=ctx)
        log_call.assert_called_once()
        assert "No Such Routine" in log_call.call_args[0][0]


class TestBattery:
    @pytest.mark.parametrize(
        "old, new, expected",
        [("20", "5", True), ("5", "5", False), ("5", "80", False), (None, "5", True)],
    )
    def test_notifies_on_entering_critical(self, ctx, log_call, old, new, expected):
        on_event = _capture("add_status_listener", lambda: battery.setup(ctx))
        device = m.Device("16", "front door", "hubitat")
        with patch.object(ctx.scheduler, "now") as now:
            on_event(m.Status(device, "battery", old, new, hubitat.HubitatSource.HUBITAT))
        log_call.assert_not_called()  # queued, not written inline
        if expected:
            func, payload = now.call_args[0]
            func(payload, ctx=ctx)
            log_call.assert_called_once_with(
                "Low battery on `front door` (CRITICAL)",
                notification=m.Notification(("battery", "front door"), "/device/"),
            )
        else:
            now.assert_not_called()

    def test_ignores_other_attrs(self, ctx, log_call):
        on_event = _capture("add_status_listener", lambda: battery.setup(ctx))
        device = m.Device("16", "front door", "hubitat")
        on_event(m.Status(device, "motion", "inactive", "active", hubitat.HubitatSource.HUBITAT))
        log_call.assert_not_called()


TRIGGER = m.Broker("16", origin="hubitat", log_source=m.LogSource.EXTERNAL)


def _capture(name, fn):
    captured = {}
    with patch.object(broker, name, side_effect=lambda listener: captured.setdefault("fn", listener)):
        fn()
    return captured["fn"]


def _remote(device_id):
    return m.Device(device_id, "remote", "hubitat")
