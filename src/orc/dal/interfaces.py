from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from orc.dal.audio import pyaudio
from orc.dal.blaster import broadlink
from orc.dal.broker import paho
from orc.dal.chromecast import pychromecast
from orc.dal.findhub import nova
from orc.dal.holiday import polygon
from orc.dal.hub import hubitat
from orc.dal.push import webpush
from orc.dal.secrets import bws
from orc.dal.weather import open_meteo
from orc.model import (
    AppContext,
    BleKey,
    Capability,
    DeviceEnum,
    DeviceState,
    MediaUrl,
    Message,
    Notification,
    PushSubscription,
    RetryStats,
    Secrets,
    SoundState,
    Status,
    WeatherCondition,
)


class SecretsService(Protocol):
    def fetch_secrets(self) -> Secrets: ...


class WeatherService(Protocol):
    def fetch_weather(self, now: datetime, lat: float, lon: float) -> frozenset[WeatherCondition]: ...
    def fetch_temperature(self, now: datetime, lat: float, lon: float) -> float | None: ...


class HolidayService(Protocol):
    def market_holiday(self, today: date) -> bool: ...


class Adapter(Protocol):
    topic_roots: tuple[str, ...]
    device_types: tuple[str, ...]

    def attach(self, publish: Callable[[Message], None]) -> None: ...
    def decode(self, topic: str, doc: dict[str, Any]) -> tuple[Status, ...]: ...
    def encode(self, device: DeviceEnum, command: Any) -> tuple[Message, ...]: ...
    def snapshot(self) -> tuple[DeviceState, ...]: ...
    def start(self) -> None: ...
    def discover(self, messages: Sequence[Message]) -> dict[str, tuple[str, frozenset[Capability]]]: ...


type OnMessage = Callable[[str, bytes], None]
type OnHeard = Callable[[str, datetime], None]


class OnQueueEvent(Protocol):
    def __call__(self, *, queue: Any, job: Any, ctx: AppContext) -> None: ...


class BrokerService(Protocol):
    def register(self, adapter: Adapter) -> None: ...
    def start(self, on_message: OnMessage) -> None: ...
    def command(self, device: DeviceEnum, value: Any) -> None: ...
    def discover(self, adapter: Adapter, secrets: Secrets, timeout: float = 3.0) -> dict[str, tuple[str, frozenset[Capability]]]: ...


class AudioService(Protocol):
    def speak(self, device: DeviceEnum, text: str) -> None: ...
    def alert(self, device: DeviceEnum, path: str) -> None: ...
    def set_volume(self, device: DeviceEnum, lvl: int) -> None: ...
    def fetch_state(self, device: DeviceEnum) -> SoundState: ...


class ChromecastService(Protocol):
    def fetch_state(self, device: DeviceEnum) -> SoundState: ...
    def download_youtube(self, id: str, path: Path) -> str: ...
    def speak(self, device: DeviceEnum, text: str) -> None: ...
    def pause(self, device: DeviceEnum) -> None: ...
    def play(self, device: DeviceEnum, stream_url: MediaUrl, title: str) -> None: ...
    def resume(self, device: DeviceEnum) -> None: ...
    def stop(self, device: DeviceEnum) -> None: ...
    def set_volume(self, device: DeviceEnum, lvl: int) -> None: ...


class BlasterService(Protocol):
    def tv_toggle(self, device: DeviceEnum, codes_file: str) -> None: ...


class PushService(Protocol):
    def public_key(self) -> str: ...
    def send(self, subscription: PushSubscription, title: str, body: str, notification: Notification) -> None: ...


class HubService(Adapter, Protocol):
    def fetch_retry_stats(self) -> tuple[RetryStats, ...]: ...


class FindHubService(Protocol):
    def identity_key(self, device: str) -> BleKey: ...


class Services(NamedTuple):
    secrets: SecretsService = bws
    weather: WeatherService = open_meteo
    holiday: HolidayService = polygon
    broker: BrokerService = paho
    chromecast: ChromecastService = pychromecast
    blaster: BlasterService = broadlink
    hub: HubService = hubitat
    audio: AudioService = pyaudio
    push: PushService = webpush
    findhub: FindHubService = nova
