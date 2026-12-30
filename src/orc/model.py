import importlib
import math
import string
import threading
import typing
from collections.abc import Callable, ItemsView, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from enum import Enum, EnumType, StrEnum, auto
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple, NewType, Protocol, Self, TypeIs, override
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from orc_engine import cast, engine
from orc_engine import model as em
from orc_queue import AnyJob, CronJob, Event, Job, JobQueue

from orc.collections import LockedDict

if TYPE_CHECKING:
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import rsa
    from flask import Blueprint

    from orc import Config as OrcConfig
    from orc import api as _api
    from orc.log import Log


type Listener = Callable[[Status], None]
type DeviceCommand = em.Command[em.Condition, Devices]
type Commands = tuple[DeviceCommand, ...]
type Dispatch = Callable[[AppContext, DeviceEnum, DeviceCommand], None]
type StateProvider = Callable[[], list[DeviceStatus]]
type PluginFunc = Callable[[AppContext, str | None], object]
type HubDevices = Mapping[str, tuple[str, frozenset[Capability]]]  # by the name the hub gives each
type ImmutableHashable = None | bool | int | float | str | datetime | UUID | tuple[ImmutableHashable, ...] | frozenset[ImmutableHashable]


SUNRISE = "sunrise"
SUNSET = "sunset"

SKIP_REPLAY_TAG = "skip-replay"

OFF = "off"
ON = "on"
STOP = "stop"
RESUME = "resume"
PAUSE = "pause"
FOLLOW = "follow"
THEME_WORK_DAY = "work day"
THEME_DAY_OFF = "day off"
UNASSIGNED_ROOM = "Unassigned"


_LOG_SOURCES: dict[str, int] = {}


ORC_SYSTEM_SNAPSHOT = "ORC_SYSTEM_SNAPSHOT"


class Host(NamedTuple):
    host: str
    mac: str


class Person(NamedTuple):
    name: str
    hosts: tuple[Host, ...]


class BleTag(NamedTuple):
    person: str
    name: str


class BleKey(NamedTuple):
    eik: bytes
    anchor: int  # unix seconds of the tag's clock zero (its pair date)


class TagClock(NamedTuple):
    offset: int  # tag clock minus the pair-date estimate, in seconds
    heard: int
    eid: bytes | None = None


class Tag(NamedTuple):
    person: str
    key: BleKey
    clock: TagClock | None


class ThemeOverride(NamedTuple):
    name: str
    start: date
    end: date


class PushSubscription(NamedTuple):
    endpoint: str
    public_key: str
    auth_secret: str


class Notification(NamedTuple):
    tag: tuple[str, ...]
    url: str = "/log/"


class Remote(NamedTuple):
    device: DeviceEnum
    button: int
    event: str
    action: str


class ButtonGroup(NamedTuple):
    id: str
    title: str


class SceneButton(NamedTuple):
    id: str
    group: str
    stripe_from: time | None
    stripe_to: time | None


_REQUIRED: Any = None


class _FromFields[T](Protocol):
    """A class built from fields named at run time, whose types were checked where they were read."""

    def __call__(self, **fields: object) -> T: ...


class Settings(NamedTuple):
    """Core settings from ``setting`` config lines. loader.validate
    refuses a config without the _REQUIRED ones; the rest default here when the line is omitted."""

    base_url: str = _REQUIRED
    lan_domain: str = _REQUIRED
    jobs_db: str = _REQUIRED
    media_dir: str = ""
    lat: float = _REQUIRED
    long: float = _REQUIRED
    broadlink_codes: str = _REQUIRED
    mqtt_host: str = _REQUIRED
    warning_device: DeviceEnum = _REQUIRED
    attention_device: DeviceEnum = _REQUIRED
    emergency_device: DeviceEnum = _REQUIRED
    tz: ZoneInfo = ZoneInfo("America/New_York")
    hubitat_url: str = "http://hubitat.example"
    http_timeout: int = 5
    port: int = 8000
    presence_hours: int = 9
    checkin_hours: int = 1
    sunset_lead_hours: int = 1
    emergency_routine: str = _REQUIRED

    @classmethod
    def build(cls, **values: object) -> Settings:
        if "tz" in values:
            values["tz"] = ZoneInfo(str(values["tz"]))
        return typing.cast("_FromFields[Settings]", cls)(**values)


@dataclass(frozen=True)
class RetryStats:
    id: str
    failed: int
    clean: int
    retried: int


@dataclass(frozen=True)
class DeviceStatus:
    name: str
    details: dict[str, object]
    label: str | None = None
    action: str | None = None


class Capability(Enum):
    change_level = auto()
    color = auto()


class LogSourceEnum(StrEnum):
    def __init__(self, value: str) -> None:
        if value in _LOG_SOURCES:
            raise ValueError(f"Log source {value!r} is already registered")
        _LOG_SOURCES[value] = len(_LOG_SOURCES)

    @property
    def badge_color(self) -> str:
        # Qualitative-palette construction (hue-spaced, constant chroma):
        # https://colorspace.r-forge.r-project.org/articles/hcl_palettes.html
        # with two deviations: hues follow the golden angle instead of 360/n, so
        # a new source lands in the largest remaining hue gap and never recolors
        # earlier ones; and lightness alternates between two bands rather than
        # staying constant, because colorblind vision flattens hue — the
        # lightness step is what keeps adjacent badges apart.
        i = _LOG_SOURCES[self]
        return f"oklch({0.585 if i % 2 else 0.485} 0.10 {i * 137.5 % 360})"


class LogSource(LogSourceEnum):
    ROUTINE = "routine"
    MANUAL = "manual"
    SYSTEM = "system"
    PLUGIN = "plugin"
    EXTERNAL = "external"


class ButtonEvent(StrEnum):
    PUSHED = "pushed"
    HELD = "held"
    DOUBLE_TAPPED = "doubleTapped"
    RELEASED = "released"


class WeatherCondition(StrEnum):
    SUNNY = "SUNNY"
    CLOUDY = "CLOUDY"


class Alarm(StrEnum):
    WARNING = "WARNING"
    ATTENTION = "ATTENTION"
    EMERGENCY = "EMERGENCY"


@dataclass(frozen=True)
class CA:
    cert: x509.Certificate
    key: rsa.RSAPrivateKey


@dataclass(frozen=True)
class Certificate:
    cert_pem: bytes


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    source: str


@dataclass(frozen=True)
class DeviceState:
    device: Device
    attributes: dict[str, em.Value]
    last_activity: str | None


class SourceEnum(StrEnum): ...


class Source(SourceEnum):
    ORC = "orc"
    EXTERNAL = "external"


@dataclass(frozen=True)
class Status:
    device: Device
    attribute: str
    old: em.Value
    new: em.Value
    source: SourceEnum


@dataclass(frozen=True)
class Message:
    topic: str
    payload: dict[str, object] | str | None
    retain: bool = False


def whole(value: object) -> int:
    """A device's number, which may come as an int, a float or text."""
    return int(float(str(value)))


class BatteryLevel(StrEnum):
    CRITICAL = "CRITICAL"
    LOW = "LOW"
    MID = "MID"
    HIGH = "HIGH"

    @property
    def is_critical(self) -> bool:
        return self is BatteryLevel.CRITICAL

    @classmethod
    def from_fraction(cls, value: object, out_of: int) -> BatteryLevel:
        pct = whole(value) * 100 // out_of
        if pct <= 10:
            return cls.CRITICAL
        elif pct <= 25:
            return cls.LOW
        elif pct <= 75:
            return cls.MID
        else:
            return cls.HIGH


@dataclass(frozen=True, eq=False)
class Trigger:
    name: str
    log_source: LogSourceEnum = field(kw_only=True)
    id: UUID = field(default_factory=uuid4, kw_only=True)

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID):
            raise TypeError(f"Trigger id must be a UUID, not {type(self.id).__name__}")

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Trigger):
            return NotImplemented
        return self.id == other.id

    @override
    def __hash__(self) -> int:
        return hash(self.id)

    @override
    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, eq=False)
class Broker(Trigger):
    origin: str = ""

    @override
    def __str__(self) -> str:
        return f"{self.origin}:{self.name}"


class Button(Trigger): ...


@dataclass(frozen=True)
class Notified: ...


@dataclass(frozen=True)
class Link:
    url: str


@dataclass(frozen=True)
class Skipped:
    reason: str


@dataclass(frozen=True)
class Collapse:
    pass


type LineAttr = Notified | Link | Skipped | Collapse


@dataclass(init=False)
class Text:
    template: str
    values: dict[str, object]

    def __init__(self, template: str, /, **values: object) -> None:
        self.template = template
        self.values = values

    @classmethod
    def literal(cls, text: str) -> Text:
        return cls("{text}", text=text)

    def plain(self) -> str:
        return _PLAIN.format(self.template, **self.values)


class Line(NamedTuple):
    timestamp: datetime
    text: Text
    source: LogSourceEnum
    thread: UUID | None
    metadata: frozenset[LineAttr] = frozenset()

    @property
    def notified(self) -> bool:
        return any(isinstance(attr, Notified) for attr in self.metadata)

    @property
    def skipped(self) -> str | None:
        return next((attr.reason for attr in self.metadata if isinstance(attr, Skipped)), None)

    @property
    def link(self) -> str | None:
        return next((attr.url for attr in self.metadata if isinstance(attr, Link)), None)

    @property
    def collapse(self) -> bool:
        return any(isinstance(attr, Collapse) for attr in self.metadata)


QueueName = NewType("QueueName", str)


class Queue:
    ADHOC = QueueName("adhoc")
    FETCH = QueueName("fetch")
    IOT = QueueName("iot")
    PRESENCE = QueueName("presence")


class Lane(StrEnum):
    DEVICES = "devices"
    BACKGROUND = "background"


@dataclass
class IotJob:
    rule: Routine
    routine_id: str


class Speak(str):
    pass


class MediaUrl(str):
    content_type: ClassVar[str]


class AlertVideo(MediaUrl):
    content_type = "video/mp4"


class Stream(MediaUrl):
    content_type = "audio/mp3"
    name: str

    def __new__(cls, url: str, name: str) -> Self:
        stream = super().__new__(cls, url)
        stream.name = name
        return stream


class YouTubeId(str):
    pass


class MediaKind(StrEnum):
    YOUTUBE = "youtube"
    ALERT = "alert"


class MediaFile(NamedTuple):
    name: str
    kind: MediaKind
    title: str
    created: datetime


class AcMode(StrEnum):
    COOL = "cool"
    FAN_ONLY = "fan_only"
    ECON = "econ"
    DRY = "dry"


@dataclass(frozen=True)
class AcState:
    power: str | None = None
    mode: str | None = None
    fan_mode: str | None = None
    current_temperature: float | None = field(default=None, compare=False, kw_only=True)  # moves on its own
    temperature: float | None = None

    def attributes(self) -> dict[str, em.Value]:
        known: dict[str, em.Value] = asdict(self)
        return known

    @classmethod
    def from_attributes(cls, attributes: Mapping[str, object]) -> AcState:
        return typing.cast("_FromFields[AcState]", cls)(**attributes)

    @override
    def __str__(self) -> str:
        if self.power == OFF:
            return OFF
        elif self.mode and self.fan_mode and self.temperature is not None:
            return f"{self.mode}:{self.fan_mode}:{round(self.temperature)}"
        return self.mode or self.power or "?"


class ColorMode(StrEnum):
    RGB = "RGB"
    CT = "CT"


@dataclass(frozen=True)
class LightState:
    switch: str | None = None
    level: int | None = None
    hue: int | None = None
    saturation: int | None = None
    color_temperature: int | None = None
    color_mode: ColorMode | None = None

    @override
    def __str__(self) -> str:
        if self.switch == OFF:
            return OFF
        elif self.hue is not None:
            return f"hue:{self.hue}:{self.saturation}"
        elif self.color_temperature is not None:
            return f"ct:{self.color_temperature}"
        elif self.level is not None:
            return str(self.level)
        return self.switch or "?"


def fuzzy_eq(a: object, b: object) -> bool:
    match a, b:
        case AcState(), AcState():
            if a.power is None or b.power is None:
                return False
            elif a.power == OFF and b.power == OFF:
                return True
            pairs = ((a.power, b.power), (a.mode, b.mode), (a.fan_mode, b.fan_mode), (a.temperature, b.temperature))
            return all(x is None or y is None or x == y for x, y in pairs)
        case LightState(), LightState():
            if a.switch == OFF and b.switch == OFF:
                return True
            fields = (
                (a.switch, b.switch),
                (a.color_mode, b.color_mode),
                (a.level, b.level),
                (a.hue, b.hue),
                (a.saturation, b.saturation),
            )
            if any(x is not None and y is not None and x != y for x, y in fields):
                return False
            x, y = a.color_temperature, b.color_temperature
            return x is None or y is None or _within_a_mired(x, y)
        case _:
            return a == b


class Playback(StrEnum):
    PLAYING = "playing"
    PAUSED = "paused"
    STOPPED = "stopped"


@dataclass
class SoundState:
    what: DeviceEnum
    content: str | None
    volume: int
    playback: Playback = Playback.STOPPED


@dataclass
class AcStatus:
    what: DeviceEnum
    state: AcState | None


@dataclass
class Plugin:
    name: str
    module: ModuleType
    section: str | None = None  # a section is what renders a button; None = no button
    icon: str = "rocket-launch"


@dataclass
class CallablePlugin(Plugin):
    func: PluginFunc = field(kw_only=True)
    section: str = "scene"
    delay: timedelta = field(default_factory=timedelta)


class ThemeEntry(NamedTuple):
    when: time | str
    routine: Routine
    routine_id: str


@dataclass
class Theme:
    name: str
    entries: tuple[ThemeEntry, ...] = ()


@dataclass
class Secrets:
    market_holidays_url: str = ""
    mqtt_user: str = ""
    mqtt_password: str = ""
    vapid_private_key: str = ""
    find_hub_username: str = ""
    find_hub_aas_token: str = ""
    find_hub_android_id: str = ""
    find_hub_owner_key: str = ""

    # Dynamically named secrets: plugin-consumed keys. A key with a fixed
    # in-repo consumer belongs on a typed field instead.
    other: dict[str, str] = field(default_factory=dict)


class JobFunc[T](Protocol):
    def __call__(self, payload: T, *, ctx: AppContext) -> object: ...


def run_at(job: AnyJob[object]) -> datetime:
    return job.run_at


def run_day(job: AnyJob[object]) -> date:
    return job.run_at.date()


_CRON_JOB: type[object] = CronJob


def is_cron(job: AnyJob[object]) -> TypeIs[CronJob[object]]:
    return isinstance(job, _CRON_JOB)


class OnQueueEvent(Protocol):
    def __call__(self, *, queue: JobQueue[object], job: AnyJob[object], ctx: AppContext) -> None: ...


class OnFailed(Protocol):
    def __call__(self, *, queue: JobQueue[object], job: AnyJob[object], error: Exception, ctx: AppContext) -> None: ...


class Scheduler(Protocol):
    def service(self, fn: Callable[[threading.Event], None], *, name: str) -> None: ...
    def queue(self, name: QueueName, *, lane: Lane, persist: bool = False) -> None: ...
    def start(self, ctx: AppContext) -> None: ...
    def resume(self) -> None: ...
    def once[T](
        self,
        func: JobFunc[T],
        when: datetime,
        payload: T | None = None,
        *,
        id: str | None = None,
        name: str | None = None,
        queue: QueueName = Queue.ADHOC,
    ) -> AnyJob[object]: ...
    def now[T](
        self, func: JobFunc[T], payload: T | None = None, *, name: str | None = None, queue: QueueName = Queue.ADHOC
    ) -> AnyJob[object]: ...
    def cron(self, func: JobFunc[None], crontab: str, *, id: str, name: str, queue: QueueName = Queue.ADHOC) -> AnyJob[object]: ...
    def sync(self, wanted: Iterable[Job[object]], queue: QueueName) -> None: ...
    def cancel(self, id: str, queue: QueueName) -> bool: ...
    def pause_job(self, id: str, disable: bool, queue: QueueName) -> bool: ...
    def run_now(self, id: str, queue: QueueName, trigger: Trigger) -> bool: ...
    def jobs(self, queue: QueueName) -> list[AnyJob[object]]: ...
    def pause_queue(self, queue: QueueName) -> None: ...
    def release_queue(self, queue: QueueName) -> None: ...
    def queues(self) -> dict[QueueName, JobQueue[object]]: ...
    def add_listener(self, event: Event, fn: OnQueueEvent | OnFailed) -> None: ...


class PluginConfigs(Protocol):
    @property
    def plugin_configs(self) -> Mapping[str, str]: ...


def _import_api() -> Api:
    return typing.cast("Api", importlib.import_module("orc.api"))


def _import_config() -> OrcConfig:
    config: OrcConfig = importlib.import_module("orc").config
    return config


def _log() -> Log:
    api = _import_api()
    log: Log = importlib.import_module("orc.log").Log(api.local_now, api.notify)
    return log


if TYPE_CHECKING:

    class Api:  # what plugins use of orc.api: as a plain module, mypy would check none of it
        DEFAULT_ALERT_PATH: str
        add_listener = staticmethod(_api.add_listener)
        add_state_provider = staticmethod(_api.add_state_provider)
        alert = staticmethod(_api.alert)
        calculate_theme = staticmethod(_api.calculate_theme)
        capture_acs = staticmethod(_api.capture_acs)
        capture_lights = staticmethod(_api.capture_lights)
        check_presence = staticmethod(_api.check_presence)
        delete_all_presence = staticmethod(_api.delete_all_presence)
        device_state = staticmethod(_api.device_state)
        device_states = staticmethod(_api.device_states)
        dewpoint = staticmethod(_api.dewpoint)
        dispatch = staticmethod(_api.dispatch)
        fetch_jobs = staticmethod(_api.fetch_jobs)
        local_now = staticmethod(_api.local_now)
        notify = staticmethod(_api.notify)
        override_scene = staticmethod(_api.override_scene)
        pause_presence = staticmethod(_api.pause_presence)
        present_names = staticmethod(_api.present_names)
        reader = staticmethod(_api.reader)
        rebuild_iot_schedule = staticmethod(_api.rebuild_iot_schedule)
        receive_mqtt = staticmethod(_api.receive_mqtt)
        register_adapter = staticmethod(_api.register_adapter)
        replay_day = staticmethod(_api.replay_day)
        restore_scene = staticmethod(_api.restore_scene)
        resume_presence = staticmethod(_api.resume_presence)
        run_action = staticmethod(_api.run_action)
        sound_states = staticmethod(_api.sound_states)
        squish = staticmethod(_api.squish)
        tv_toggle = staticmethod(_api.tv_toggle)


@dataclass
class AppContext:
    """Everything a plugin may touch, so plugins never import orc internals directly.
    The module fields are static; they default to lazy imports because this module
    can't import orc.api at import time (api imports model)."""

    scheduler: Scheduler
    engine: engine.Runtime[Devices]
    plugin_state: LockedDict[ModuleType, tuple[ImmutableHashable, ...]] = field(default_factory=LockedDict)
    plugin_memory: dict[ModuleType, object] = field(default_factory=dict)  # settings, and anything mutable
    log: Log = field(default_factory=_log)
    config: OrcConfig = field(default_factory=_import_config)
    api: Api = field(default_factory=_import_api)
    orc: ModuleType = field(default_factory=lambda: importlib.import_module("orc"))


class DeviceEnumMeta(EnumType):
    _sort: float = math.inf

    def __sub__(cls, e: set[object]) -> set[object]:
        return set(cls) - e


class DeviceEnum(Enum, metaclass=DeviceEnumMeta):
    if TYPE_CHECKING:

        @property
        @override
        def value(self) -> str: ...  # Enum's own says Any

    _value_: str
    capabilities: frozenset[Capability]
    room: str
    label: str | None

    def __new__(
        cls, value: str, capabilities: frozenset[Capability] = frozenset(), room: str | None = None, label: str | None = None
    ) -> Self:
        obj = object.__new__(cls)
        obj._value_ = value
        obj.capabilities = capabilities
        obj.room = room or UNASSIGNED_ROOM
        obj.label = label
        return obj

    @property
    def kind(self) -> str:
        return type(self).__name__


@dataclass(frozen=True)
class Devices:
    members: tuple[DeviceEnum, ...]

    def __init__(self, what: DeviceEnum | type[DeviceEnum] | Iterable[DeviceEnum] | Devices) -> None:
        if isinstance(what, Devices):
            members = what.members
        elif isinstance(what, Enum):
            members = (what,)
        else:
            members = tuple(what)
        object.__setattr__(self, "members", members)

    def all(self) -> tuple[DeviceEnum, ...]:
        return self.members

    def one(self) -> DeviceEnum:
        if len(self.members) != 1:
            raise ValueError(f"expected exactly one device, got {len(self.members)}: {self.members}")
        return self.members[0]


SnapShot = em.SnapShot[Devices]
Routine = em.Rule[Devices]


@dataclass(frozen=True)
class AdhocAction(em.Action[Devices]):
    name: str | None = None
    delay: timedelta = timedelta()
    snapshot: timedelta | None = None
    section: str | None = None
    reset: bool = True

    def __post_init__(self) -> None:
        if self.snapshot and self.delay:
            raise ValueError("snapshot and delay cannot both be set")
        if self.snapshot and not self.reset:
            raise ValueError("snapshot and reset=false cannot both be set")


@dataclass(frozen=True)
class PersonSubject(em.Subject):
    name: str


@dataclass(frozen=True)
class AnyoneSubject(em.Subject):
    pass


@dataclass(frozen=True)
class WeatherSubject(em.Subject):
    pass


@dataclass(frozen=True)
class OutsideTemperatureSubject(em.Subject):
    pass


@dataclass(frozen=True)
class Present(em.Condition):
    name: str

    @override
    def holds(self, world: em.World) -> bool:
        return world.read(PersonSubject(self.name)) is True

    @override
    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True)
class Anyone(em.Condition):
    @override
    def holds(self, world: em.World) -> bool:
        return world.read(AnyoneSubject()) is True


@dataclass(frozen=True)
class Weather(em.Condition):
    condition: WeatherCondition

    @override
    def holds(self, world: em.World) -> bool:
        return self.condition in cast.instance(world.read(WeatherSubject()), frozenset)

    @override
    def __str__(self) -> str:
        return self.condition.value


class DeviceNamespace:
    """Device type name -> enum class, built fresh per config load, reached as
    ``registry.devices.Light`` (dot access, no per-device wrapper). A name in
    _KNOWN_DEVICE_TYPES that this particular config never declared resolves to an
    empty enum instead of raising, so core code can read e.g. ``registry.devices.Sensor``
    unconditionally regardless of whether a given config declares that type."""

    _KNOWN_DEVICE_TYPES: ClassVar[frozenset[str]] = frozenset({"Light", "Chromecast", "BroadLink", "AC", "USB", "Sensor"})

    def __init__(self, **enums: type[DeviceEnum]) -> None:
        self._enums().update(enums)

    def __getattr__(self, name: str) -> type[DeviceEnum]:
        if name not in self._KNOWN_DEVICE_TYPES:
            raise AttributeError(name)
        return DeviceEnum(name, {}, module="orc")  # type: ignore[call-arg,arg-type,return-value]

    def __contains__(self, name: str) -> bool:
        return name in self._enums()

    def device(self, kind: str, name: str) -> DeviceEnum | None:
        try:
            return self._enums()[kind][name]
        except KeyError:
            return None

    def items(self) -> ItemsView[str, type[DeviceEnum]]:
        return self._enums().items()

    def _enums(self) -> dict[str, type[DeviceEnum]]:
        return typing.cast("dict[str, type[DeviceEnum]]", vars(self))


@dataclass
class Registry:
    """What plugins registered. Device fields are keyed by device type name, `button_labels` by button id."""

    devices: DeviceNamespace
    device_icons: dict[str, str]
    controllable_devices: frozenset[str]
    dispatch_handlers: dict[str, Dispatch]
    scripts: dict[str, Path]
    button_labels: dict[str, str]
    state_providers: dict[str, StateProvider]
    setup_hooks: list[Callable[[AppContext], object]]
    blueprints: list[tuple[str, str, Blueprint]] = field(default_factory=list)
    secrets: dict[str, Callable[[str], object]] = field(default_factory=dict)


class _PlainFormatter(string.Formatter):
    @override
    def convert_field(self, value: object, conversion: str | None) -> object:
        if conversion == "c":
            return value
        converted: object = super().convert_field(value, conversion)
        return converted


_PLAIN = _PlainFormatter()


def _within_a_mired(a: int, b: int) -> bool:
    if a == 0 or b == 0:
        return a == b
    return abs(1_000_000 / a - 1_000_000 / b) <= 1  # the wire carries mireds, so 3000K reads back as 3003
