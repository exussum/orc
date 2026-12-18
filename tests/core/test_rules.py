from orc_engine import model as em

from orc import model as m
from tests.harness import Light


def test_devices_cmd_keys_dict_by_value():
    seen = {em.Command(m.Devices(Light.KITCHEN), m.ON): "a on"}
    assert seen[em.Command(m.Devices(Light.KITCHEN), m.ON)] == "a on"
    assert em.Command(m.Devices(Light.DEN), m.ON) not in seen
    assert em.Command(m.Devices(Light.KITCHEN), m.OFF) not in seen
