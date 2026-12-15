import os
import signal
import time
from datetime import timedelta

from orc_engine import model as em

from orc import model as m
from orc.decorators import connected  # noqa: F401
from orc.log import ActiveTrigger, Message

_LIGHT_TEST_WINDOW = timedelta(minutes=10)
_LIGHT_TEST_SETTLE_SECONDS = 10


def back_on_schedule(ctx: m.AppContext, device: str | None) -> None:
    ctx.api.check_presence()
    ctx.api.replay_day(ctx.api.local_now())


def execute_plugin(ctx: m.AppContext, plugin: m.CallablePlugin, device: str | None) -> None:
    plugin.func(ctx, device)


def light_test(ctx: m.AppContext, device: str | None) -> None:
    def report(expect_on: bool) -> None:
        wrong = sorted(
            device.name
            for c in ctx.api.capture_lights()
            if (device := c.subject.one()) not in ctx.config.virtual_devices and (c.value != m.OFF) != expect_on
        )
        if wrong:
            template = Message.LIGHT_TEST_STILL_OFF if expect_on else Message.LIGHT_TEST_STILL_ON
            ActiveTrigger.update(log_source=m.LogSource.PLUGIN)
            ctx.log.write(template.format(names=", ".join(wrong)))

    end = ctx.api.local_now() + _LIGHT_TEST_WINDOW
    ctx.api.override_scene("light_test", (em.Command(m.Devices(ctx.config.devices.Light), m.OFF),), end, "light_test")
    time.sleep(_LIGHT_TEST_SETTLE_SECONDS)
    report(expect_on=False)
    ctx.api.dispatch((em.Command(m.Devices(ctx.config.devices.Light), m.ON),), force=True)
    time.sleep(_LIGHT_TEST_SETTLE_SECONDS)
    report(expect_on=True)
    ctx.api.restore_scene("light_test", ctx.config.default_config.commands)


def rebuild_jobs(ctx: m.AppContext, device: str | None) -> None:
    ctx.api.rebuild_jobs()


def reboot(ctx: m.AppContext, device: str | None) -> None:
    os.kill(os.getppid(), signal.SIGTERM)


def sound_test(ctx: m.AppContext, device: str | None) -> None:
    # The Chromecasts fetch /api/alert.mp4 from this server, and the request thread (gunicorn threads=1) is busy until we return.
    ctx.scheduler.now(_sound_test_job, name="Sound Test")


def _sound_test_job(payload: None, *, ctx: m.AppContext) -> None:
    for severity in m.Alarm:
        ctx.api.alert(severity, text=Message.SOUND_TEST_TEXT)
