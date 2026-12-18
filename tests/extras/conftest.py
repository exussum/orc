from datetime import UTC
from unittest.mock import create_autospec

import pytest
import time_machine

import orc
from orc import api
from orc import model as m
from tests.helpers import NOW


@pytest.fixture(autouse=True)
def ctx(ctx: m.AppContext) -> m.AppContext:
    fake_api = create_autospec(api)
    fake_api.local_now.side_effect = api.local_now
    fake_api.device_state.side_effect = lambda target: next(
        (s for s in fake_api.device_states.return_value if str(s.device.id) == target or s.device.name == target), None
    )
    ctx.api = fake_api
    return ctx


@pytest.fixture
def frozen_clock(ctx, monkeypatch):
    monkeypatch.setattr(orc.config, "settings", orc.config.settings._replace(tz=UTC))
    with time_machine.travel(NOW, tick=False) as frozen:
        ctx.frozen = frozen
        yield frozen
