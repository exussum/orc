from functools import partial

from orc_engine import cast as engine_cast
from orc_engine import model as em

import orc_extras.entrance_sensor
from orc.kernel.declarations import Declaration
from orc.kernel.grammar import group, integer, scalar
from orc.kernel.loader import cast_device, load_plugin_config
from orc.model import AppContext, Commands, Routine
from orc_extras.entrance_sensor import plugins
from orc_extras.entrance_sensor.model import Messages, Rules, Sensor, Settings, Timed

# Presence is paused and purged at the door event, so cleanup only counts tags
# heard after it.
MIN_BLE_CLEANUP_MINUTES = 1
CONFIG = "orc_extras/entrance_sensor"
GRAMMAR = """
setting <key> <value>
message <log> <message>
rules <trigger> <routine>
timed <name> <start> <stop> <routine>
"""


def declare(config: object) -> Declaration:
    return Declaration(setup=[setup])


def setup(ctx: AppContext) -> None:
    cfg = load_plugin_config(
        CONFIG,
        ctx.config,
        GRAMMAR,
        serializers={
            "setting": scalar(
                Settings,
                types={
                    "cleanup_delay_minutes": integer,
                    "entrance": cast_device,
                    "patio_door": cast_device,
                    "snapshot": integer,
                },
            ),
            "message": scalar(Messages),
            "rules": group(partial(_rule, ctx)),
            "timed": group(partial(_timed, ctx)),
        },
    )
    settings: Settings = cfg.setting
    messages: Messages = cfg.message
    rules: dict[str, list[str]] = cfg.rules
    timed: dict[str, list[Timed]] = cfg.timed
    sensor = Sensor(settings, messages, Rules(**{trigger: rows[0] for trigger, rows in rules.items()}), _windows(timed))
    names = tuple(person.name for person in ctx.config.people)
    if sensor.setting.listener not in names:
        raise ValueError(f"unknown listener {sensor.setting.listener!r} — expected one of {names}")
    if ctx.config.tags and sensor.setting.cleanup_delay_minutes < MIN_BLE_CLEANUP_MINUTES:
        raise ValueError(f"cleanup_delay_minutes {sensor.setting.cleanup_delay_minutes} — BLE tags need at least {MIN_BLE_CLEANUP_MINUTES}")
    ctx.plugin_state[orc_extras.entrance_sensor] = ()  # no visit
    ctx.api.add_listener(partial(plugins._on_event, ctx, sensor))


def _routine_commands(ctx: AppContext, name: str) -> Commands:
    # An ad_hoc's delay/snapshot are UI affordances - the plugin runs the
    # commands immediately, composing the reset base exactly like api.run_action.
    if (ad_hoc := ctx.config.ad_hoc_routines.get(name)) is not None:
        base = ctx.config.reset_config.commands if ad_hoc.reset else ()
        return (*base, *ad_hoc.commands)
    if (routine := ctx.config.routines.get(name)) is not None:
        return routine.commands
    raise ValueError(f"unknown routine {name!r} — expected an ad_hoc name or routine id")


def _rule(ctx: AppContext, routine: str) -> str:
    ctx.config.ad_hoc_routines[routine]
    return routine


def _timed(ctx: AppContext, start: str, stop: str, routine: str) -> Timed:
    return Timed(engine_cast.clock(start), engine_cast.clock(stop), _routine_commands(ctx, routine))


def _windows(timed: dict[str, list[Timed]]) -> tuple[Routine, ...]:
    return tuple(
        Routine(
            tuple(em.Step(em.During(row.start, row.stop), command) for row in rows for command in row.commands),
            name=name,
        )
        for name, rows in timed.items()
    )
