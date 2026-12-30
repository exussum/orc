import os
import sys
from pathlib import Path
from typing import NoReturn, cast

from command_cfg import ConfigError
from orc_engine import model as em

from orc import model as m
from orc.collections import of_type
from orc.dal.interfaces import Services
from orc.dal.secrets import stub as secrets_stub
from orc.kernel.declarations import Declaration, build_registry, collect_declarations
from orc.kernel.loader import Parsed, check_secrets, parse_config, pick_services, validate

Light: type[m.DeviceEnum] = m.DeviceEnum("Light", {}, module="orc")  # type: ignore[call-arg,arg-type,assignment]
Chromecast: type[m.DeviceEnum] = m.DeviceEnum("Chromecast", {}, module="orc")  # type: ignore[call-arg,arg-type,assignment]
BroadLink: type[m.DeviceEnum] = m.DeviceEnum("BroadLink", {}, module="orc")  # type: ignore[call-arg,arg-type,assignment]
AC: type[m.DeviceEnum] = m.DeviceEnum("AC", {}, module="orc")  # type: ignore[call-arg,arg-type,assignment]
USB: type[m.DeviceEnum] = m.DeviceEnum("USB", {}, module="orc")  # type: ignore[call-arg,arg-type,assignment]
Sensor: type[m.DeviceEnum] = m.DeviceEnum("Sensor", {}, module="orc")  # type: ignore[call-arg,arg-type,assignment]


class ConfigNotLoadedError(AttributeError):
    pass


def _module_names() -> dict[str, object]:
    return cast("dict[str, object]", globals())


class Config:
    ad_hoc_routines: dict[str, m.AdhocAction]
    button_groups: tuple[m.ButtonGroup, ...]
    buttons: tuple[m.SceneButton, ...]
    config_dir: str
    default_config: em.Rule[m.Devices]
    people: tuple[m.Person, ...]
    plugin_configs: dict[str, str]
    plugins: tuple[m.Plugin, ...]
    providers: Services
    registry: m.Registry
    remotes: tuple[m.Remote, ...]
    reset_config: em.Rule[m.Devices]
    rooms: dict[str, em.Action[m.Devices]]
    routines: dict[str, em.Rule[m.Devices]]
    schedule_routines: dict[str, em.Rule[m.Devices]]
    secrets: m.Secrets
    services: dict[type[object], object]
    settings: m.Settings
    tags: tuple[m.BleTag, ...]
    themes: dict[str, m.Theme]
    virtual_devices: set[m.DeviceEnum]

    def __init__(self) -> None:
        _module_names()["config"] = self

    def __getattr__(self, name: str) -> NoReturn:
        raise ConfigNotLoadedError(f"orc config not loaded (reading {name!r}): the entry point must call config.load() first")

    def load(self, secrets: m.Secrets | None = None, zigbee_config: m.HubDevices | None = None) -> None:
        if secrets is None:
            self._load(m.Secrets(), {})
            secrets = self.providers.secrets.fetch_secrets()
            self._check_secrets(secrets)
        if zigbee_config is None:
            zigbee_config = self.providers.broker.discover(self.providers.hub, secrets)
        self._load(secrets, zigbee_config)

    def _load(self, secrets: m.Secrets, zigbee_config: m.HubDevices) -> None:
        self.config_dir = os.getenv("ORC_CONFIG_DIR", "src")
        self.secrets = secrets
        plugins_dir = Path(self.config_dir) / "plugins"
        self.plugin_configs = {p.relative_to(plugins_dir).with_suffix("").as_posix(): p.read_text() for p in plugins_dir.glob("**/*.ccfg")}

        parsed = parse_config((Path(self.config_dir) / "config.ccfg").read_text(), zigbee_config)
        declarations = collect_declarations(parsed.plugin_modules, self.plugin_configs)
        parsed.services = pick_services(declarations, parsed.providers)
        validate(parsed)
        self._install(parsed, declarations)

        self.default_config = self.routines["ROUTINE_DEFAULT"]
        self.reset_config = self.routines["ROUTINE_RESET"]
        self.schedule_routines = {e.routine_id: e.routine for theme in self.themes.values() for e in theme.entries}
        self.rooms = parsed.room

    @property
    def devices(self) -> m.DeviceNamespace:
        return self.registry.devices

    def plugin(self, id: str) -> m.CallablePlugin | None:
        return next((p for p in of_type(self.plugins, m.CallablePlugin) if p.name == id), None)

    def plugins_in(self, section: str) -> tuple[m.Plugin, ...]:
        return tuple(p for p in self.plugins if p.section == section)

    def services_for[S](self, services: type[S]) -> S:
        return cast("S", self.services[services])

    def _check_secrets(self, secrets: m.Secrets) -> None:
        if self.providers.secrets is secrets_stub:
            return
        if problems := check_secrets(secrets, self.registry.secrets):
            raise ConfigError("Secrets: " + "; ".join(f"{name} {problem}" for name, problem in problems.items()))

    def _install(self, parsed: Parsed, declarations: dict[str, Declaration]) -> None:
        self.settings = parsed.setting
        self.plugins = parsed.plugins

        if "orc.api" in sys.modules:  # a load can run before api is imported (the blank pass, extras conftest) — and needs no dispatch
            core: Declaration = sys.modules["orc.api"].declare_core()
            declarations["orc.api"] = core

        _module_names().update(parsed.enums)
        self.registry = build_registry(declarations, parsed.enums)
        self.virtual_devices = parsed.virtual_devices

        self.people = parsed.person
        self.services = parsed.services
        self.providers = self.services_for(Services)
        self.tags = parsed.tag
        self.routines = parsed.routine
        self.themes = parsed.theme
        self.ad_hoc_routines = parsed.ad_hoc
        self.remotes = parsed.remote
        self.buttons = parsed.button
        self.button_groups = parsed.group


config = Config()
