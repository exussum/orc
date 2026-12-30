# orc_extras

An out-of-tree orc plugin package. This README walks through how a plugin is set
up, using the `entrance_sensor` plugin in this package as the working example. For everything else (running orc,
devices, secrets, environment), see the [main README](../README.md).

## What a plugin is

A plugin is a separate pip-installable package that depends on `orc` and
exposes one or more plain functions. orc discovers them by dotted path from
`plugin` lines in `config.ccfg` — there is no entry-point registration.

```
extras/
├── pyproject.toml                    # package named orc_extras, depends on orc
└── src/
    └── orc_extras/
        └── entrance_sensor/
            ├── __init__.py           # grammar, declare(), setup()
            ├── plugins.py            # everything that runs after boot
            └── web.py                # Flask blueprint, if any
```

`pyproject.toml` is minimal — the only requirement is a dependency on `orc`:

```toml
[project]
name = "orc_extras"
version = "0.0.1"
requires-python = ">=3.14"
dependencies = [
    "orc==0.0.1",
]
```

## 1. Write the plugin function

A plugin function is called as `fn(ctx, device)`: the `AppContext` and the
device name from the invocation, `None` when none was passed. Which section
the plugin is registered under (step 2) decides where its button appears:

| Section  | Called as         | When                                                      |
| -------- | ----------------- | --------------------------------------------------------- |
| `scene`  | `fn(ctx, None)`   | user presses its button on the Scene page                 |
| `system` | `fn(ctx, None)`   | user presses its button on the System page                |
| `device` | `fn(ctx, <name>)` | clicked from a device row (`/api/run/<id>?device=<name>`) |

Event-driven plugins don't need a `<function>` of their own, but `plugin`
lines still drive discovery: a package is only imported because a `plugin`
line names it, and only then does its `declare()` hook run. A package
containing nothing but event-driven plugins gets a bare line:

```
plugin 'Entrance Sensor' orc_extras.entrance_sensor
```

The entrance sensor in
[`src/orc_extras/entrance_sensor/plugins.py`](src/orc_extras/entrance_sensor/plugins.py)
wires itself in its package's `setup()` hook, registered by `declare()` — it
receives the context and registers an MQTT device listener
(`ctx.api.add_listener`) and a state-page section
(`ctx.api.add_state_provider`).

A plugin that reads secrets lists them in what `declare()` returns, as
`secrets={name: shape}` where the shape is a `cast` function (`cast.url`,
`cast.pem_cert`, ...), or `str` for any text. Startup checks every declared
secret before any `setup()` runs, and `orc-secrets` lists them. A plugin
whose secret names come from its own config parses that config inside
`declare()`, by handing `load_plugin_config` the `config` it is given,
as the travel and calendar plugins do.

### The context

`AppContext` (defined in `orc/model.py`) is a small dataclass that hands a
plugin everything it may touch, so plugins never import orc internals
directly:

| Field               | What it is              | What it provides                                                                                                                                                              |
| ------------------- | ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ctx.api`           | `orc.api` module        | The verbs of the system. Everything a plugin does to the outside world goes through this module.                                                                              |
| `ctx.config`        | runtime configuration   | What the operator decided. The parsed `config.ccfg` plus environment settings.                                                                                                |
| `ctx.engine`        | `orc_engine` `Runtime`  | The rule evaluator. `ctx.engine.evaluate(...)` answers rules and watches against live reads; scene snapshots go through `ctx.api.override_scene` and `ctx.api.restore_scene`. |
| `ctx.scheduler`     | `Scheduler` protocol    | Deferred work. `once`, `now`, `cron`, and `cancel` let a plugin queue a follow-up job to run at a later time instead of acting immediately.                                   |
| `ctx.orc`           | top-level `orc` package | The devices themselves. The enums used to say which device a config applies to.                                                                                               |
| `ctx.plugin_config` | parsed config dict      | What `setup()` parsed from the plugin's `.ccfg`, keyed by the plugin's module. In memory, made again at every start.                                                          |
| `ctx.plugin_state`  | saved state dict        | What the plugin has to remember, keyed by the plugin's module. Kept in SQLite, so it survives a restart.                                                                      |

`ctx.plugin_state` acts like a dict, but every read asks the database and every
assignment writes to it:

- It holds `None`, `bool`, `int`, `float`, `str`, `tuple`, `frozenset`, `UUID`,
  datetimes with a timezone, and dicts of these. Anything else raises
  `TypeError`. Services and adapters travel as arguments, and secrets stay in
  `ctx.config.secrets`.
- Changing a dict inside it, however deep, is saved. Lists and sets are refused
  because changing one after reading it would not be: store a new tuple or
  frozenset instead.
- `setup()` decides what a restart keeps. Assigning a field starts it again,
  and `setdefault` keeps what was saved. Start again anything that depends on
  the last run, such as a job that was waiting or a connection.
- What is saved may come from an older version of the plugin. Give a field a new
  name when you change what it holds.
- Each write reaches the disk, so don't save something on every event.

For work scheduled to run later (this plugin queues a follow-up job with
`ctx.scheduler.once`), write the job function as `(payload, *, ctx)`: the
scheduler passes both by name at run time.

## 2. Register it in config.ccfg

Add a `plugin` line to `$ORC_CONFIG_DIR/config.ccfg`: a display name, the
plugin's package, an optional function name (imported from the package
itself, so it must be re-exported there — for example
`from orc_extras.lg_tv.plugins import pair_tv` makes the bare name `pair_tv`
resolve), `--section` (required when a function is named), and `--icon`:

```
plugin 'Pair LG TV' orc_extras.lg_tv pair_tv --section device --icon tv
```

A plugin that talks to an outside service lists it in a `Services` class in
its package, with the real module as the default, and `declare()` returns it
to orc:

```python
class Services(NamedTuple):
    tv: WebOsBackend = webos


def declare(config: Any) -> Declaration:
    return Declaration(services=Services, setup=[setup])
```

A `provider` line in `config.ccfg` picks another module:

```
provider orc_extras.lg_tv tv orc_extras.lg_tv.dal.stub
```

The plugin reads whichever it is from `ctx.config.services_for(Services).tv`.

## 3. Install it

Install the plugin package into the same environment as orc:

```sh
pip install ./extras            # alongside: pip install ./data .
```

(For development, `pip install -e ./extras`.)

Restart orc; the function is imported when `config.ccfg` is parsed at startup.
A bad dotted path fails fast with a config error at that point, not at
trigger time.

## Optional: give it a config file

Call `load_plugin_config` from the package's setup hook with a grammar
describing the file's commands and a `command_cfg` serializer — `scalar()`,
`group()`, or `array()` — wrapping a factory per declared command:

```python
from functools import partial
from typing import Any, NamedTuple

from command_cfg import group, scalar
from orc.kernel.loader import cast_device, load_plugin_config

CONFIG = "orc_extras/entrance_sensor"
GRAMMAR = """
setting <key> <value>
message <log> <message>
rules <trigger> <routine>
timed <name> <start> <stop> <routine>
"""


class Settings(NamedTuple):
    entrance: DeviceEnum
    snapshot: int


def _rule(ctx, **values: Any) -> str:
    ctx.config.ad_hoc_routines[values["routine"]]
    return values["routine"]


def setup(ctx):
    sensor = load_plugin_config(
        CONFIG,
        ctx.config,
        GRAMMAR,
        serializers={
            "setting": scalar(Settings, types={"entrance": cast_device, "snapshot": engine_cast.int}),
            "message": scalar(Messages),
            "rules": group(partial(_rule, ctx)),
            "timed": group(partial(_timed, ctx)),
        },
    )
```

(Abbreviated: `Messages`, `Timed`, `_timed`, and `_routine_commands` are
omitted, and `Settings` is shown with fewer fields than the real one — see
[`src/orc_extras/entrance_sensor/__init__.py`](src/orc_extras/entrance_sensor/__init__.py)
for the full plugin.)

The grammar is one docopt-shaped usage pattern per line, parsed by command-cfg; the first word is the command.
Values arrive as strings; a serializer's `types=` mapping (field name to
callable) coerces the ones that need it — here `entrance` becomes a device
enum member and `snapshot` an `int`. Anything not listed in `types=` stays
a string, so a factory that needs a non-primitive value (`<routine>`
resolved to commands against the main config's ad_hoc routines and routine
ids, `<start>`/`<stop>` parsed into times) does that conversion itself, as
`_rule`/`_timed` do above:

- **`scalar(...)` commands** (`setting`, `message`) take exactly two
  placeholders. Their key/value pairs accumulate across the file (a repeated
  key is an error) and the factory is called once at the end with them as
  keyword arguments: `sensor.setting.entrance`. A `NamedTuple` factory
  makes every field required, so a missing setting fails at load.
- **`group(...)` commands** (`rules`, `timed`) call their factory once per
  line with the line's fields as keyword arguments; rows collect in dicts of
  lists keyed by the first placeholder: `sensor.rules["present"]`. This
  plugin narrows the open-keyed dict right after loading —
  `Rules(**sensor.rules)` — so a missing or misspelled trigger also fails at
  load.

Each `rules` line names an ad_hoc by id from the main `config.ccfg`, run exactly
as tapping it in the UI would, `--delay` and reset included; `shutdown` is
the exception, dispatched under the plugin's own snapshot. Each `timed` line
names an ad_hoc id or a routine id, resolved to commands at load and dispatched
directly with the reset base composed in. The `timed` windows are scanned in
file order and the first one containing the current time wins, so an
overlapping window placed higher up overrides the ones below it. The winning
window's routine is dispatched when the sensor goes active; reactions to
arrival itself (e.g. pausing media, turning on a light) belong in a `react`
rule on the same sensor instead (see the [react README](src/orc_extras/react/README.md)). The cleanup job dispatches only `rules`
routines (`present`, `absent`, `shutdown`).

If the main config defines BLE `tag` lines, `cleanup_delay_minutes` must be
at least 1. The cleanup pauses presence at the door event and only counts
evidence heard afterwards, and a staying tag's advertisements can drop out
for most of a minute, so a faster cleanup could read someone still home as
absent; `setup()` rejects the config at startup.

Because this package is outside the `orc` package, the config name is
namespaced as `<package>/<name>`, so the file lives at:

```
$ORC_CONFIG_DIR/plugins/orc_extras/entrance_sensor.ccfg
```

For example:

```
setting cleanup_delay_minutes  2
setting entrance               Sensor.ENTRANCE_SENSOR
setting patio_door             Sensor.PATIO_DOOR
setting active_event           active
setting inactive_event         inactive
setting snapshot               45
setting listener               Rex

message log_present   'Trigger sensor off: skip (people present)'
message log_door_open 'Trigger sensor off: skip (patio door open)'
message log_absent    'Trigger sensor off: skip (listener home)'
message log_shutdown  'Trigger sensor off: applying OFF'
message log_nobody    'Entrance motion with nobody tracked before or after'

rules inside   'All Lights Off'
rules present  Silence
rules absent   Dog
rules shutdown 'All Lights Off'

timed Day   8:00  22:00 'All Lights On'
timed Night 22:00 8:00  Silence
```

The config loads once at startup in `setup()`. Boot is strict: if the file
is missing or malformed, `setup()` raises, and orc exits instead of running
without the plugin.

## Tests

Tests run standalone from this directory (`extras/`) — `pyproject.toml` puts
the parent `orc` sources on `pythonpath`, so no install is needed:

```sh
cd extras
pytest
```
