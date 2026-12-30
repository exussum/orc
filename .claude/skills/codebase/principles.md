# Owner's rules and design principles

Decisions, not facts the code shows: don't move code toward a different principle without asking. Read before a design change, a review, or touching boot, persistence, presence, alerts or plugins. Rules only: file locations go in `map.md`, how the code behaves in its topic note.

## Working rules

- Prod is operator-only: Claude never SSHes to the Pi. Deploys, restarts, prod log reads go through the operator; debugging usually starts and ends at the UI activity log.
- Commands for the operator's own terminal use tcsh: `setenv X y` or `env X=y cmd`, never `export X=y` or an `X=y cmd` prefix.
- After a UI or server change, check it on the dev server (`preview-change`) and report what you saw; tests alone don't close a UI change. Hardware-facing changes: from the dev machine on the house LAN (`live-house-devices`).
- Unrelated bugs found mid-task: report, don't fix. Adjacent cleanup of code being touched is welcome as its own commit.
- Cloud APIs (TomTom, market holidays, open-meteo, aviation data) ride free tiers: cache aggressively, never poll (hence `orc_travel_places`, a geocode cache).

## Code standards

- Layering: `interfaces/` → `api` → `dal`; nothing reaches past its neighbour; sole exception `runner`'s boot wiring (broker register/start, `net.presence`, constructing `Scheduler`). `import-linter` enforces interfaces → dal, core → plugins, plugin → plugin (contracts in `pyproject.toml`).
- Plugins reach runtime state only through `ctx`, passed explicitly. Callbacks core calls without arguments (listeners, state providers, threads) are bound with `partial(fn, ctx)` in `setup`; values that change go in `ctx.plugin_state[<plugin module>]`, one tuple of immutable values (`m.ImmutableHashable`, so mypy refuses locks, lists and services); parsed settings, and anything mutable, go in `ctx.plugin_memory[<plugin module>]`, first stored in `setup`. Neither holds services or adapters. Plugins import orc's leaf modules (`model`, `log` for `ActiveTrigger`, `kernel.cast`, `kernel.declarations`, `kernel.loader`, `plugins`, `collections`, `security`) and `orc_engine`, never `orc`, `orc.config` or `orc.api` at top level (`declarations._check_contract` catches module-level holds; review the rest). Plugin needs are solved plugin-side; core isn't extended for one plugin. Isolation between plugins: `plugins.md`.
- mypy runs strict. `ctx.api` is typed by `m.Api`, a list of the `orc.api` functions plugins use: a plugin that needs another one adds it there, and mypy reports it until then. `disallow_any_expr` is on for every file, with no overrides: give a value its type once, on the line where it enters (`rows: list[Row] = response.json()`, `cast("State", ctx.plugin_memory[...])`, a file in `stubs/` for a library without types). Grammars use `orc.kernel.grammar`, and caches use `orc.decorators.cached`, because `command_cfg`'s and `functools`' own are untyped.
- DAL backends read `orc.config` at use (`orc.config.secrets.<field>`, `orc.config.settings.<field>`), never at import or as a boot-time argument.
- Module layout: docstring, imports, constants and one-line type aliases, public classes, public functions, private classes, private functions; callers above callees; no `# --- section ---` markers.
- `match` over `if`/`isinstance` when branching on a value's type, decomposing it (class patterns, tuple or sequence unpacking), or testing one subject against enum members; `if/elif/else` for other exclusive conditions.
- Nothing for symmetry: no flag, branch or config key no code path consumes.
- Operator-tunable values live in `config.ccfg`. Internal literals stay inline until reused or unclear, then become module-local `UPPER_CASE`.
- Core user-visible strings go through `log.Message`; plugins keep their own.
- Every trigger is built at its call site, never a shared constant: triggers are equal by id, so a shared one would make separate causes equal (`model/triggers.md`).
- command-cfg factories return NamedTuples or models, never dicts.
- Timezones: every datetime aware in `config.settings.tz`; "now" is `api.local_now()`; every scheduler trigger gets the tz; external times converted at the boundary (iCal `.astimezone(tz)`, open-meteo's `timezone` parameter). A naive datetime is a bug.
- Newest Python syntax (`requires-python`); CPython upgrades are opportunistic.
- Never touch `sys.path` or set pytest's `pythonpath`. Importable code is an installed workspace package.

## Runtime

- Strict boot, forgiving runtime: anything wrong at boot (config errors, failed discovery, bad secrets) kills the process loudly; once running, retry, log, keep going.
- One process: one Granian worker, one blocking thread, plus Flask, queue and paho threads. In-memory state is safe by that invariant plus `decorators.audio_lock` and `collections.LockedDict`. Add nothing assuming several workers; don't move shared state into the database to "fix" that. A dying scheduler thread sends SIGTERM to its parent (Granian's main process), so supervisor restarts orc; Granian has no hung-request timeout.
- One long-lived instance (prod on the Pi) plus throwaway dev servers: migrations and compatibility concern one database.
- The Pi's constraint is CPU (memory and disk have headroom). Keep sustained CPU low and boot fast: new code adds no boot-time work (exception: the media sync, which keeps `media_dir` and `orc_media` in step).
- Clean boot log: startup prints only exceptions and stub-provider warnings; silence library noise at its source.
- The activity log is a live view (in memory, capped at `Log.SIZE`), deliberately not persisted.

## Persistence

- `jobs_db` runs WAL on the Pi's SD card, so every write counts: no per-event rows; throttle what must persist (durations written in batches). Not backed up.
- Ask, with reason and alternatives, before a schema change breaking existing rows in `orc_lg_tv` (webOS pairing keys: re-pairing the TV) or `orc_theme_override`. `orc_travel_places` is a cache but refilling costs API calls. `orc_durations`, `orc_push_subscriptions`, `orc_media` and the queue stores are expendable; job payloads change freely.

## Product boundaries

- Hubitat and Chromecast hardware are effectively end-of-life: keep their seams thin (DAL provider contracts) so replacing is cheap; don't migrate early.
- Local-first: LAN protocols (local ThinQ2 for the AC, local piper TTS, mosquitto on the same box). Cloud only for data that exists only there (weather, holidays, flights). Sanctioned exception: Chromecast announcements use Google TTS because piper is slow on the Pi. Alert videos use piper (rendered once per text, then cached in `media_dir`).
- Unauthenticated app; auth is the reverse proxy's job. The config file is trusted input: device expressions and react `if` text go through a bare `eval`.
- Alerts: emergency (leaks) may fire at any hour; warning and attention audio must not wake anyone. Leak response stays alert-only: people close valves.
- Presence stops at home or away: no location history, patterns or per-person analytics. Guests are invisible by design (a guest alone means "nobody home"); no guest heuristics.
- No voice input, no energy monitoring: orc speaks, it doesn't listen.
- The AC belongs to `lg_ac` alone; BroadLink IR is TV power-on only; IR AC codes are legacy.
- Piper voice `en_GB-alba-medium` is deliberate; don't swap it.

## Releases and dependencies

- Rollback is revert and redeploy: the registry keeps only the latest build. Deploys are batched, on demand; interdependent orc and deploy-config changes deploy together.
- Dependencies exact-pinned, bumped by dependabot; bump freely when useful. `orc`, `orc_data`, `orc_extras` never get a version bump, so installs use `--reinstall-package`.
- GPLv3: new dependencies and vendored assets must be license-compatible.

## Docs and UI

- Docs are public: READMEs follow the Google developer documentation style; the quick start must work for a stranger. Markdown tables stay column-aligned.
- `examples/plugin/example/` is the canonical plugin template; a plugin-contract change not updating it is incomplete. `examples/configs/` holds copyable per-plugin config samples.
- Every page works on phone and desktop; a mobile quirk is a regression.
- No bundler: new JS libraries are vendored into `static/vendor/`; app code is plain ES modules, nothing global (npm only for `tests/js`).
- Tailwind output is generated into `static/generated/`, never hand-edited or committed. Inputs named in `src/css/tailwind.src.css`; an `@source` with a wildcard directory and no file pattern matches nothing, so plugin templates are listed as `*/templates/**/*.html`. A class missing from a plugin page is usually this.
