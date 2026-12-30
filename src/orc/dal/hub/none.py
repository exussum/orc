from collections.abc import Callable, Sequence

from orc import model as m

topic_roots: tuple[str, ...] = ()
device_types: tuple[str, ...] = ()


def attach(publish: Callable[[m.Message], None]) -> None:
    pass


def decode(topic: str, doc: dict[str, object]) -> tuple[m.Status, ...]:
    return ()


def encode(device: m.DeviceEnum, command: object) -> tuple[m.Message, ...]:
    return ()


def snapshot() -> tuple[m.DeviceState, ...]:
    return ()


def start() -> None:
    pass


def fetch_retry_stats() -> tuple[m.RetryStats, ...]:
    return ()


def discover(messages: Sequence[m.Message]) -> dict[str, tuple[str, frozenset[m.Capability]]]:
    return {}
