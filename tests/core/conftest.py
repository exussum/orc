from unittest.mock import patch

import pytest

from orc import api, config


@pytest.fixture
def command_dispatch():
    with patch.object(api, "dispatch") as dispatch:
        yield dispatch


@pytest.fixture
def light_capture():
    with patch.object(api, "capture_lights") as capture:
        yield capture


@pytest.fixture
def config_ad_hoc():
    def install(routines, **overrides):
        return patch.multiple(config, ad_hoc_routines=routines, **overrides)

    return install
