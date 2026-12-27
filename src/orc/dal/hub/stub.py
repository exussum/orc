"""Hubitat's own messages, which the stub broker's hub speaks, without the past log."""

from orc import model as m
from orc.dal import warn_stub
from orc.dal.hub.hubitat import REQUIRED_SECRETS, attach, decode, device_types, discover, encode, namespaces, snapshot, start

__all__ = [
    "REQUIRED_SECRETS",
    "attach",
    "decode",
    "device_types",
    "discover",
    "encode",
    "fetch_retry_stats",
    "namespaces",
    "snapshot",
    "start",
]

warn_stub("hub")


def fetch_retry_stats() -> tuple[m.RetryStats, ...]:
    return ()
