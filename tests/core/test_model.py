import pytest
from orc_engine import model as em

from orc import model as m
from tests.harness import Light


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (m.AcState(power=m.OFF), m.AcState(power=m.OFF, mode="cool", fan_mode="low", temperature=72), True),
        (m.AcState(power=m.ON, mode="cool"), m.AcState(power=m.ON, mode="cool", fan_mode="low", temperature=72), True),
        (m.AcState(power=m.ON, mode="cool"), m.AcState(power=m.ON, mode="fan_only", fan_mode="low", temperature=72), False),
        (m.AcState(power=m.ON, mode="cool", current_temperature=70), m.AcState(power=m.ON, mode="cool", current_temperature=75), True),
        (m.AcState(), m.AcState(), False),
        (m.AcState(mode="cool"), m.AcState(power=m.ON, mode="cool"), False),
        (m.AcState(power=m.ON), m.AcState(power=m.ON, mode="cool"), True),
        (m.LightState(color_temperature=3000), m.LightState(color_temperature=3003), True),
        (m.LightState(color_temperature=3000), m.LightState(color_temperature=3100), False),
        (m.LightState(switch=m.OFF, level=10), m.LightState(switch=m.OFF, level=90), True),
        (m.AcState(power=m.ON), m.LightState(switch=m.ON), False),
        (m.LightState(switch=m.ON), "on", False),
        (None, None, True),
        (None, m.AcState(power=m.ON), False),
        (m.AcState(power=m.ON), None, False),
        ("playing", "playing", True),
        ("playing", "paused", False),
    ],
)
def test_fuzzy_eq(a, b, expected):
    assert m.fuzzy_eq(a, b) is expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [(0, 0, True), (0, 3000, False), (3000, 0, False), (3000, 3003, True), (3000, 3100, False)],
)
def test_ct_compare_tolerates_zero(a, b, expected):
    assert m._within_a_mired(a, b) is expected


def test_state_eq_exact_unlike_fuzzy_eq():
    assert m.AcState(power=m.ON, mode="cool") != m.AcState(power=m.ON, mode="cool", fan_mode="low", temperature=72)
    assert m.AcState(power=m.OFF) != m.AcState(power=m.OFF, mode="cool")
    assert m.AcState(power=m.ON, mode="cool", current_temperature=70) == m.AcState(power=m.ON, mode="cool", current_temperature=75)
    assert m.LightState(color_temperature=3000) != m.LightState(color_temperature=3003)
    assert m.LightState(switch=m.OFF, level=10) != m.LightState(switch=m.OFF, level=90)


def test_devices_cmd_keys_dict_by_value():
    seen = {em.Command(m.Devices(Light.KITCHEN), m.ON): "a on"}
    assert seen[em.Command(m.Devices(Light.KITCHEN), m.ON)] == "a on"
    assert em.Command(m.Devices(Light.DEN), m.ON) not in seen
    assert em.Command(m.Devices(Light.KITCHEN), m.OFF) not in seen
