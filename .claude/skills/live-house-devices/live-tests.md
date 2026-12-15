# Live suite (`tests/live/`)

Only when asked: it plays audio in the house. Afterwards read the device with `fetch_state` to confirm teardown restored it.

- **Gate:** `pytest --live CONFIG_DIR`, declared in `tests/conftest.py`; `tests/live/conftest.py`'s `house_config` loads that dir's `config.ccfg` and restores orc's config after. No `--live` → skip; no `config.ccfg` → fail.
- **Command:** `uv run pytest --live <house config dir> tests/live` (same config as the boot recipe). Needs the house network (DNS for hostnames) and internet (yt-dlp, Google TTS); off it the first raising adapter call fails with a DNS error.
- **Nothing local in git:** path typed per run, devices by config name only (hostnames stay in the house config). `commit` greps for both.
- **Unnoticeable:** lowest non-zero volume (`fetch_state` reads unreachable as 0), skip in-use devices, restore in teardown. `tests/live/conftest.py` overrides root `no_sleep` so real adapter waits apply. New live tests follow these rules.
- **`test_chromecast.py`** calls `src/orc/dal/chromecast/pychromecast.py` directly, not `api.dispatch` (no log rows, pushes or announcements), on the cast in its `CHROMECAST` constant. Each step compares the whole `SoundState` (content, volume, playback): `content` is set while paused too; unreachable reads `STOPPED` at 0. Tests: a yt-dlp stream through play, pause, resume, stop (polling `fetch_state`); idle read launches no app (`test_idle_read_launches_no_app`: app id before and after `fetch_state` match, since a media status query on an idle cast launches the media app and chimes; idle display runs Backdrop); volume read-back; `speak` long enough to still be playing at read-back. Checks reported status, not audio.
- **Fixture teardown is `try/finally` around the volume change**, so a failing setup check still restores; code after `yield` doesn't run if the fixture raises before yielding.
- **`volume`:** casts store a 32-bit float, so the adapter rounds `volume_level * 100`; `int()` reads one step low. Unit test: `test_cast_volume_rounds_level` in `tests/core/test_dal.py`.
