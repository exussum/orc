"""LG window-AC local control (ThinQ2 "clip" protocol).

Replaces LG's cloud: serves the device's enrollment over HTTP, speaks its MQTT
dialect as a adapter on orc's broker connection, decodes its TLV state, and exposes
control. The
enrollment routes live on the ``web`` blueprint (mounted at ``/api/lg_ac/enroll``);
nginx presents the LG cert on :443 and rewrites the device's root paths to it.
"""

import typing
from collections import deque
from functools import partial
from types import ModuleType
from typing import NamedTuple

from orc_engine import cast

import orc_extras.lg_ac
from orc.kernel.declarations import Declaration
from orc.kernel.grammar import boolean, fqdn, integer, scalar
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext, Secrets
from orc_extras.lg_ac import api, plugins, web
from orc_extras.lg_ac.dal import capture
from orc_extras.lg_ac.dal.mqtt import thinq
from orc_extras.lg_ac.model import Settings

CONFIG = "orc_extras/lg_ac"
GRAMMAR = """
setting <key> <value>
"""


_SECRET_CA_CERT = "LG_THINQ_CA_CERT"
_SECRET_CA_KEY = "LG_THINQ_CA_KEY"


class Services(NamedTuple):
    ac: ModuleType = thinq


class State(NamedTuple):
    settings: Settings
    frames: deque[dict[str, object]]  # the last ones captured


def setup(ctx: AppContext) -> None:
    cfg = load_plugin_config(
        CONFIG,
        ctx.config,
        GRAMMAR,
        serializers={
            "setting": scalar(
                Settings,
                types={
                    "hostname": fqdn,
                    "fqdn": fqdn,
                    "https_advertise": integer,
                    "mqtts_advertise": integer,
                    "capture": boolean,
                },
            ),
        },
    )
    s: Settings = cfg.setting
    if s.fqdn.endswith(".example"):
        raise RuntimeError("lg_ac: set 'fqdn' in lg_ac.ccfg to this server's real FQDN (still the .example placeholder)")
    state = State(s, deque(maxlen=capture.MAX_FRAMES))
    adapter = typing.cast("type[thinq.Thinq]", ctx.config.services_for(Services).ac.Thinq)(
        {str(device.value): device.label or device.name for device in ctx.config.devices.AC},
        partial(capture.record, state.frames) if s.capture else None,
    )
    ctx.plugin_memory[orc_extras.lg_ac] = state
    secrets: Secrets = ctx.config.secrets
    api.configure(secrets.other[_SECRET_CA_CERT].encode(), secrets.other[_SECRET_CA_KEY].encode())
    ctx.api.register_adapter(adapter)
    ctx.api.add_state_provider("AC", partial(plugins._ac_status, adapter, ctx))


def declare(config: object) -> Declaration:
    return Declaration(
        services=Services,
        setup=[setup],
        blueprints={"enroll": web.lg_ac_bp},
        secrets={
            _SECRET_CA_CERT: cast.pem_cert,
            _SECRET_CA_KEY: cast.pem_key,
        },
    )
