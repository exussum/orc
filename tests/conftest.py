import os
from unittest.mock import patch

import pytest

os.environ["ORC_CONFIG_DIR"] = "tests/core"
os.environ["ORC_QUIET_STUBS"] = "1"

import orc  # noqa: E402
from orc import model as m  # noqa: E402

orc.config.load(m.Secrets(), {})


def pytest_addoption(parser):
    parser.addoption("--live", metavar="CONFIG_DIR", help="run tests/live against the real devices in the house config at CONFIG_DIR")


@pytest.fixture(autouse=True)
def no_sleep():
    with patch("time.sleep"):
        yield
