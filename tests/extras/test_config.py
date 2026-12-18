from datetime import time, timedelta
from types import SimpleNamespace

import pytest
from orc_engine import cast
from orc_engine import model as em
from orc_extras import calendar, entrance_sensor
from orc_extras.calendar.plugins import CONFIG, GRAMMAR, SERIALIZERS, Feed
from orc_extras.entrance_sensor import Settings

import orc
from orc import model as m
from orc.kernel.declarations import Declarations
from orc.kernel.loader import load_plugin_config
from orc.model import DeviceEnum, Devices

from .conftest import plugin_config


class Light(DeviceEnum):
    KITCHEN = ("1", frozenset([m.Capability.change_level]))
    DEN = ("2", frozenset())
    LAMP = ("3", frozenset())
    STUDY = ("4", frozenset([m.Capability.change_level, m.Capability.color]))


class Chromecast(DeviceEnum):
    KITCHEN = "kitchen-cast"


class Sensor(DeviceEnum):
    HALL = "5"


LIGHTS_OFF = em.Command(Devices(Light), "off")
SILENCE = em.Command(Devices(Chromecast), "stop")
DOG = em.Command(Devices(Chromecast), "resume")
RESET = em.Command(Devices(Light), "on")
DAY = em.Command(Devices(Light), 20)
NIGHT = em.Command(Devices(Light), 1)
DEVICE_ENUMS = {"Light": Light, "Chromecast": Chromecast, "Sensor": Sensor}


@pytest.fixture
def entrance_ctx(ctx):
    ctx.config.registry = orc.config.registry
    ctx.config.plugin_configs = plugin_config(entrance_sensor, "entrance_sensor")
    ctx.config.people = (m.Person("Rex", ()),)
    ctx.config.tags = []
    ctx.config.reset_config = SimpleNamespace(commands=(RESET,))
    ctx.config.ad_hoc_routines = {
        "AD_HOC_LIGHTS_OFF": m.AdhocAction((LIGHTS_OFF,), name="Lights Off", reset=False),
        "AD_HOC_SILENCE": m.AdhocAction((SILENCE,), name="Silence", reset=False),
        "AD_HOC_DOG": m.AdhocAction((DOG,), name="Dog", delay=timedelta(minutes=6)),
        "AD_HOC_DAY_SCENE": m.AdhocAction((DAY,), name="Day Scene", reset=False),
        "AD_HOC_NIGHT_SCENE": m.AdhocAction((NIGHT,), name="Night Scene", reset=False),
        "AD_HOC_LAMP_OFF": m.AdhocAction((LIGHTS_OFF,), name="Lamp Off", reset=False),
    }
    return ctx


def test_entrance_cfg_loads(entrance_ctx):
    entrance_sensor.setup(entrance_ctx)
    sensor = entrance_ctx.api.add_listener.call_args.args[0].args[1]
    assert sensor.setting == Settings(
        cleanup_delay_minutes=2,
        entrance=Sensor.HALL,
        patio_door=Sensor.HALL,
        active_event="active",
        inactive_event="inactive",
        snapshot=45,
        listener="Rex",
    )
    assert sensor.message.log_shutdown == "Trigger sensor off: applying OFF"
    assert sensor.rules.shutdown == "AD_HOC_LAMP_OFF"
    assert sensor.rules.absent == "AD_HOC_DOG"
    night = em.Step(em.During(time(22, 0), time(8, 0)), NIGHT)
    assert em.Rule((night,), name="Night") in sensor.timed


def test_entrance_ble_needs_slower_cleanup(entrance_ctx):
    config = entrance_ctx.config.plugin_configs[entrance_sensor.CONFIG]
    entrance_ctx.config.plugin_configs[entrance_sensor.CONFIG] = config.replace("cleanup_delay_minutes  2", "cleanup_delay_minutes  0")
    entrance_ctx.config.tags = [m.BleTag("Rex", "Rex Tag")]
    with pytest.raises(ValueError, match="cleanup_delay_minutes"):
        entrance_sensor.setup(entrance_ctx)


def test_calendar_declares_feeds_as_urls():
    builder = Declarations(plugin_configs=plugin_config(calendar, "calendar"))
    calendar.declare(builder)
    assert builder.secrets == {"ICS_URL": cast.url, "ICS_URL_PERSONAL": cast.url}


def test_calendar_cfg_loads(ctx):
    ctx.config.plugin_configs = plugin_config(calendar, "calendar")
    loaded = load_plugin_config(CONFIG, ctx.config, GRAMMAR, SERIALIZERS)
    assert loaded.setting == calendar.plugins.Settings(
        backend="orc_extras.calendar.dal.stub",
        cron="10,25,40,55 8-21 * * *",
        window_hours=20,
        max_events=50,
        warning_minutes=2,
        http_timeout=120,
    )
    assert loaded.feed == [
        Feed("work", "ICS_URL", "work day"),
        Feed("personal", "ICS_URL_PERSONAL", "day off"),
        Feed("backup", "ICS_URL", None),
    ]
