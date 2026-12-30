import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import NamedTuple
from typing import cast as typed

from command_cfg import ConfigError
from flask import Blueprint
from orc_engine import cast

from orc import plugins as core_plugins
from orc.dal.interfaces import Services
from orc.model import AppContext, DeviceEnum, DeviceNamespace, Dispatch, Registry, StateProvider


@dataclass(frozen=True, kw_only=True)
class Declaration:
    controllable: Iterable[str] = ()
    icons: Mapping[str, str] = field(default_factory=dict)
    dispatch: Mapping[str, Dispatch] = field(default_factory=dict)
    state_providers: Mapping[str, StateProvider] = field(default_factory=dict)
    setup: Iterable[Callable[[AppContext], object]] = ()
    scripts: Iterable[Path] = ()
    button_labels: Mapping[str, str] = field(default_factory=dict)
    blueprints: Mapping[str, Blueprint] = field(default_factory=dict)
    secrets: Mapping[str, Callable[[str], object]] = field(default_factory=dict)
    services: Callable[[], NamedTuple] | None = None


_ORC = Declaration(
    services=Services,
    secrets={
        "market_holidays_url": cast.url,
        "vapid_private_key": cast.key32,
        "find_hub_username": str,
        "find_hub_aas_token": str,
        "find_hub_android_id": str,
        "find_hub_owner_key": cast.hex32,
    },
)


def collect_declarations(modules: Iterable[ModuleType], plugin_configs: Mapping[str, str]) -> dict[str, Declaration]:
    config = SimpleNamespace(plugin_configs=plugin_configs)
    declarations = {"orc": _ORC}
    for module in modules:
        if module is core_plugins or module.__name__ in declarations:
            continue
        _check_contract(module)
        declared: Declaration = module.declare(config)
        declarations[module.__name__] = declared
    return declarations


def build_registry(declarations: Mapping[str, Declaration], enums: dict[str, type[DeviceEnum]]) -> Registry:
    declared = declarations.values()
    return Registry(
        devices=DeviceNamespace(**enums),
        device_icons=_merge(d.icons for d in declared),
        controllable_devices=frozenset(name for d in declared for name in d.controllable),
        dispatch_handlers=_merge(d.dispatch for d in declared),
        scripts={path.name: path for d in declared for path in d.scripts},
        button_labels=_merge(d.button_labels for d in declared),
        state_providers=_merge(d.state_providers for d in declared),
        setup_hooks=[hook for d in declared for hook in d.setup],
        blueprints=[(name.split(".")[-1], path, bp) for name, d in declarations.items() for path, bp in d.blueprints.items()],
        secrets=_merge(d.secrets for d in declared),
    )


def _merge[V](parts: Iterable[Mapping[str, V]]) -> dict[str, V]:
    return {key: value for part in parts for key, value in part.items()}


def _check_contract(module: ModuleType) -> None:
    import orc

    banned = tuple(obj for obj in (orc, orc.config, sys.modules.get("orc.api")) if obj)
    package = [module] + [mod for name, mod in sys.modules.items() if name.startswith(module.__name__ + ".") and mod]
    held = [(f"{mod.__name__}.{name}", value) for mod in package for name, value in typed("dict[str, object]", vars(mod)).items()]
    offenders = [name for name, value in held if any(value is b for b in banned)]
    if offenders:
        raise ConfigError(
            f"Plugin {module.__name__!r} holds orc runtime globals; reach them through the AppContext: " + ", ".join(offenders)
        )
