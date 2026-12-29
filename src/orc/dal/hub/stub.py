from orc import model as m
from orc.dal import warn_stub
from orc.dal.hub.hubitat import attach, decode, device_types, discover, encode, snapshot, start, topic_roots

__all__ = [
    "attach",
    "decode",
    "device_types",
    "discover",
    "encode",
    "fetch_retry_stats",
    "snapshot",
    "start",
    "topic_roots",
]

warn_stub("hub")


def fetch_retry_stats() -> tuple[m.RetryStats, ...]:
    return ()
