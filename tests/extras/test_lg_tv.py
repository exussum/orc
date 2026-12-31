from datetime import UTC
from unittest.mock import call, patch

import pytest
from orc_engine import engine
from orc_engine import model as em
from orc_extras.lg_tv import api

import orc
from orc import api as orc_api
from orc import model as m
from orc.log import ActiveTrigger


@pytest.fixture
def mock_registry(monkeypatch):
    def install(ctx, **dispatch_by_type):
        devices = m.DeviceNamespace(**{name: cls for name, (cls, _) in dispatch_by_type.items()})
        registry = m.Registry(
            devices=devices,
            device_icons={},
            controllable_devices=frozenset(),
            dispatch_handlers={name: dispatch for name, (_, dispatch) in dispatch_by_type.items() if dispatch is not None},
            scripts={},
            button_labels={},
            state_providers={},
            setup_hooks=[],
        )
        monkeypatch.setattr(orc.config, "registry", registry)
        ctx.config.registry = registry
        orc_api.set_ctx(ctx)
        return registry

    return install


class TestDispatchLGTV:
    @pytest.fixture(autouse=True)
    def _lg_tv_enums(self, mock_registry, ctx):
        class LGTV(m.DeviceEnum):
            living_room = 1

        class WebOS(m.DeviceEnum):
            living_room = 1

        class BroadLink(m.DeviceEnum):
            living_room = 1

        self.ctx = ctx
        self.ctx.engine = engine.Runtime(UTC)
        mock_registry(ctx=self.ctx, LGTV=(LGTV, api._dispatch), WebOS=(WebOS, None), BroadLink=(BroadLink, None))
        self.lg_tv = LGTV.living_room
        self.webos = WebOS.living_room
        self.bl = BroadLink.living_room
        ActiveTrigger.set(m.Trigger("test", log_source=m.LogSource.MANUAL))

    @pytest.fixture
    def webos_off(self):
        with patch.object(api, "off") as off:
            yield off

    def test_off_powers_webos_off(self, webos_off):
        orc_api.dispatch((em.Command(m.Devices(self.lg_tv), m.OFF),))
        webos_off.assert_called_once_with(self.ctx, self.webos)

    @pytest.mark.parametrize(("tv_off", "toggles"), [(True, 1), (False, 0)], ids=["tv_off", "tv_on"])
    def test_on_toggles_broadlink_only_if_off(self, tv_off, toggles):
        with patch.object(api, "is_off", return_value=tv_off):
            orc_api.dispatch((em.Command(m.Devices(self.lg_tv), m.ON),))
        assert self.ctx.api.tv_toggle.call_args_list == [call(self.bl)] * toggles
