"""Live tests: real devices from the house config passed as --live CONFIG_DIR. Skipped without --live.

The house config (and every hostname in it) lives outside this repo; tests name devices by their config name only.
"""

from pathlib import Path

import pytest

from orc import config
from orc import model as m


@pytest.fixture(autouse=True)
def live_dir(request):
    if (value := request.config.getoption("--live")) is None:
        pytest.skip("live test: run with --live CONFIG_DIR")
    path = Path(value).expanduser()
    if not (path / "config.ccfg").is_file():
        pytest.fail(f"--live {value}: no config.ccfg there")
    return path


@pytest.fixture(autouse=True)
def no_sleep():
    """Overrides the root fixture: real devices need the adapter's real waits."""
    yield


@pytest.fixture
def house_config(live_dir, monkeypatch):
    saved = dict(vars(config))  # config is a process-wide singleton; put it back afterwards
    try:
        monkeypatch.setenv("ORC_CONFIG_DIR", str(live_dir))
        config.load(m.Secrets(), {})
        yield config
    finally:
        vars(config).clear()
        vars(config).update(saved)
