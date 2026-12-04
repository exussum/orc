# `example` plugin

Reference plugin exercising every `orc_extras` pattern. Logic bodies are stubs
(`pass`, or `raise NotImplementedError` where a value must be returned); copy it,
fill them in, and delete what you don't need.

```
example/
  __init__.py            declare() (all kinds) + setup() (load config, resolve backends, init db, set runtime)
  model.py               shared types: Settings, Widget/Zone, Runtime, ExampleJob
  plugins.py             core logic
  web.py                 Flask blueprint (/api/example/things/)
  static/example.js      scene-button browser hook
  dal/
    interfaces.py        FooService / BarService Protocols
    sqlite.py            table access, each function under @connected
    foo/  acme.py stub.py    capability: provider + stub
    bar/  globex.py stub.py
```

## Activation

A plugin runs only when the **main** config (`src/config.ccfg`) names it:

```
plugin Example example
```

Its own `.ccfg` (under `src/plugins/**`) is separate — read into
`config.plugin_configs`, consumed lazily by `load_plugin_config` in `setup()`.
No `plugin` line ⇒ the module is never imported (why `example` is inert).

## Where things go

**`__init__.py`** — the loader contract and nothing else: `GRAMMAR`, serializers,
parse factories, `declare()`, `setup()`. Nothing defined here runs after boot. A
function a `plugin` line names (`pair_tv`) is defined in `plugins.py`
and imported here so the dotted path resolves.

**`plugins.py`** — everything that runs after boot: listeners, dispatch handlers,
state providers, scheduled jobs, plugin-line functions. Bound with
`partial(fn, ctx, ...)` from `setup()`.

**`model.py`** — types shared by two modules. Inline in `__init__.py` only when
`setup()` alone uses them (`calendar`, `entrance_sensor`). Never a shared type in
`__init__.py`: importing it runs the package's `declare`/`setup`.

**`web.py`** — the Flask blueprint, mounted at `/api/<plugin>/<namespace>` by
`blueprints=` in `declare()`.

**Backends** — `dal/<capability>/<provider>.py` + `dal/<capability>/stub.py`.
Real named after the provider (`acme`, `tomtom`, `ical`, `webos`); fake always
`stub.py`. One `Protocol` per capability in `dal/interfaces.py`; type the resolved
module with it, not `ModuleType`.

**DB** — `dal/sqlite.py` owns schema + queries; each function takes `conn` first
under `@connected` (from `orc.plugins`), which opens the configured `jobs_db`.
Call `sqlite.init_db()` from `setup()`. Omit the file
if the plugin persists nothing.

**Configs** — default (`src/plugins/…`) selects the real backend; test
(`tests/fixture/…`) selects `stub`.

## Choosing a backend pattern

Both resolve the dotted path via `cast.module(...)` (`orc.kernel.cast`); they
differ only in where the backend is declared.

**A — `setting backend` in the plugin's own config** (`example`, `calendar`,
`travel`): one setting per capability, resolved in `setup()`.
```
# example.ccfg
setting foo_backend  example.dal.foo.acme
# setup(): cast.module(s.foo_backend) -> stored on Runtime, typed FooService
```

**B — `--backend` on the `plugin` line** (`lg_tv`): for a plugin with no config
file of its own; fetched via `orc.config.plugin_for(...).backend`.
```
plugin 'Pair LG TV' orc_extras.lg_tv pair_tv --section device --backend orc_extras.lg_tv.dal.webos
```

Prefer A unless the backend naturally belongs to a `plugin` line.

## Value coercion

By an explicit `types=` mapping (field name to callable) passed to the
`command_cfg` serializer — not the field annotation, and not automatic on
all-digit strings. `widget <name> <value>` gives `Widget(name, value=int)`
because `example` passes `array(Widget, types={"value": int})`. A field left
out of `types=` stays a
string; convert it in `setup()` instead, or in the row factory for
`group()`/`array()` commands that need a non-primitive value (device/state
lookups, time parsing).
