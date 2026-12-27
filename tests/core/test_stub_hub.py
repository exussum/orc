from collections import defaultdict

import pytest

from orc import api, config
from orc import model as m
from orc.dal import broker
from orc.dal.broker import stub as hub
from orc.dal.hub import hubitat
from orc.interfaces import inbound
from orc.log import ActiveTrigger
from tests.harness import SCENARIOS, Light


@pytest.fixture
def light():
    return Light.STUDY  # dims and changes colour


@pytest.fixture
def heard(light):
    """The hub, with one light on, connected to orc's real Hubitat adapter: each change orc hears, by attribute."""
    statuses = defaultdict(list)
    hub.put(light.value, {**hub._LIGHT, "switch": m.ON})
    hub.register(hubitat)
    api.add_listener(lambda status: status.old != status.new and statuses[status.attribute].append((status.old, status.new, status.source)))
    hub.start(inbound.on_message)
    return statuses


def test_devices_found_on_connecting_are_not_changes(heard, light):
    assert [state.device.id for state in broker.snapshot()] == [light.value]
    assert heard == {}


@pytest.mark.parametrize(
    ("command", "attributes"),
    [
        (m.OFF, {"switch": "off"}),
        (30, {"switch": "on", "level": "30"}),
        (m.LightState("on", hue=20, saturation=90, color_mode=m.ColorMode.RGB), {"hue": "20", "saturation": "90", "colorMode": "RGB"}),
        (m.LightState("on", 40, color_temperature=4000), {"level": "40", "colorTemperature": "4000", "colorMode": "CT"}),
    ],
)
def test_every_light_command_changes_the_light(heard, light, command, attributes):
    hub.command(light, command)
    [state] = broker.snapshot()
    assert attributes.items() <= state.attributes.items()


def test_orc_can_tell_its_own_change_from_someone_elses(heard, light):
    hub.command(light, m.OFF)
    hub.set_state(light, m.ON)
    assert heard["switch"] == [("on", "off", m.Source.ORC), ("off", "on", m.Source.EXTERNAL)]


def test_light_already_as_asked_is_sent_nothing(heard, light, monkeypatch):
    hub.command(light, m.OFF)
    monkeypatch.setattr(hub, "publish", lambda message: pytest.fail(f"sent {message}"))
    hub.command(light, m.OFF)


def test_config_devices_are_found_under_the_names_it_uses(monkeypatch):
    monkeypatch.setattr(config, "config_dir", str(SCENARIOS))
    found = hub.discover(hubitat, m.Secrets())
    assert set(found) == {"bedroom lamp", "living room desk", "entrance motion", "patio door", "FRONT", "REMOTE"}
    assert found["bedroom lamp"][1] == {m.Capability.change_level, m.Capability.color}


def test_senders_trigger_survives_the_reply(heard, light):
    trigger = ActiveTrigger.set(m.Trigger("mine", log_source=m.LogSource.SYSTEM))
    hub.command(light, m.OFF)
    assert ActiveTrigger.get() is trigger


@pytest.mark.parametrize(
    ("value", "changes"),
    [
        (m.ON, {}),
        (30, {"level": [("100", "30", m.Source.EXTERNAL)]}),
        (
            m.LightState("on", hue=20, saturation=90, color_mode=m.ColorMode.RGB),
            {
                "hue": [("0", "20", m.Source.EXTERNAL)],
                "saturation": [("0", "90", m.Source.EXTERNAL)],
                "colorMode": [("CT", "RGB", hubitat.HubitatSource.HUBITAT)],  # the hub sets this itself when the colour changes
            },
        ),
    ],
)
def test_light_set_by_hand_is_external(heard, light, value, changes):
    hub.command(light, m.OFF)
    heard.clear()
    hub.set_state(light, value)
    assert heard == {"switch": [("off", "on", m.Source.EXTERNAL)], **changes}
