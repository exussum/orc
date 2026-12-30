"""command_cfg's line kinds and orc_engine's casts with their types spelled out, so a grammar's own code gets checked."""

from collections.abc import Callable, Mapping
from types import ModuleType, SimpleNamespace
from typing import cast

import command_cfg
from orc_engine import cast as engine_cast

type Caster[T] = Callable[[str, Mapping[str, object]], T]  # reads one `setting` value; the mapping is what was parsed before it
type Kind = command_cfg.scalar | command_cfg.group | command_cfg.array | command_cfg.raw | command_cfg.each

integer: Caster[int] = engine_cast.int
number: Caster[float] = engine_cast.float
boolean: Caster[bool] = engine_cast.bool
fqdn: Caster[str] = engine_cast.fqdn
module: Callable[[str], ModuleType] = engine_cast.module


def scalar[**P](factory: Callable[P, object], types: Mapping[str, Caster[object]] | None = None) -> command_cfg.scalar:
    return command_cfg.scalar(factory, types=types or {})


def group[**P](factory: Callable[P, object], types: Mapping[str, Callable[[str], object]] | None = None) -> command_cfg.group:
    return command_cfg.group(factory, types=types or {})


def array[**P](factory: Callable[P, object], types: Mapping[str, Callable[[str], object]] | None = None) -> command_cfg.array:
    return command_cfg.array(factory, types=types or {})


def each[O, A](
    handler: Callable[[O, A], None], default: Callable[[], object] | None = None, types: Mapping[str, Callable[[str], object]] | None = None
) -> command_cfg.each:
    """O names what is parsed so far and A the fields of the line; command_cfg passes a plain dict and namespace."""
    return command_cfg.each(cast("Callable[[dict[str, object], SimpleNamespace], None]", handler), default=default, types=types or {})
