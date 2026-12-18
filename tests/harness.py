"""Harness devices shared by the core, extras and scenario suites."""

from orc import model as m


class Light(m.DeviceEnum):
    KITCHEN = ("1", frozenset([m.Capability.change_level]))
    DEN = ("2", frozenset())
    LAMP = ("3", frozenset())
    STUDY = ("4", frozenset([m.Capability.change_level, m.Capability.color]))


Chromecast = m.DeviceEnum("Chromecast", {"KITCHEN": "kitchen-cast"}, module=__name__)
USB = m.DeviceEnum("USB", {"DESK": "Speaker"}, module=__name__)
AC = m.DeviceEnum("AC", {"BEDROOM": "clip-1"}, module=__name__)
Presence = m.DeviceEnum("Presence", {"ANN": "Ann", "BO": "Bo", "CY": "Cy"}, module=__name__)
Sensor = m.DeviceEnum("Sensor", {"HALL": "5", "PATIO": "7", "FRONT": "8"}, module=__name__)
Button = m.DeviceEnum("Button", {"REMOTE": "6"}, module=__name__)


DEVICES = {
    "Light": Light,
    "Chromecast": Chromecast,
    "USB": USB,
    "AC": AC,
    "Presence": Presence,
    "Sensor": Sensor,
    "Button": Button,
}
