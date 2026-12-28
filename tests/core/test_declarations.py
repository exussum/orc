from dataclasses import fields
from types import ModuleType

import pytest
from command_cfg import ConfigError

import orc
from orc import model as m
from orc.kernel import declarations


@pytest.mark.parametrize(
    ("attrs", "error"),
    [({"config": orc.config}, "bad_plugin.*AppContext.*bad_plugin.config"), ({"anything": orc}, "bad_plugin.anything")],
    ids=["runtime_globals", "orc_package"],
)
def test_plugin_holding_orc_fails(attrs, error):
    mod = ModuleType("bad_plugin")
    vars(mod).update(attrs, declare=lambda d: None)
    with pytest.raises(ConfigError, match=error):
        declarations.collect_declarations([mod], {})


@pytest.fixture
def fake_plugin():
    """A throwaway plugin module exposing a declare(config) hook."""
    mod = ModuleType("fake_plugin_pkg")
    mod.calls = []

    def declare(config):
        mod.calls.append(1)
        return declarations.Declaration(button_labels={"Fake": "Run {device}"})

    mod.declare = declare
    return mod


def test_collect_calls_declare_hook(fake_plugin):
    declared = declarations.collect_declarations([fake_plugin], {})
    assert declared["fake_plugin_pkg"].button_labels == {"Fake": "Run {device}"}


def test_collect_dedupes_module(fake_plugin):
    declarations.collect_declarations([fake_plugin, fake_plugin], {})
    assert fake_plugin.calls == [1]


def test_collect_skips_core_modules():
    from orc import plugins as core_plugins

    assert declarations.collect_declarations([core_plugins], {}).keys() == {"orc"}


def test_orc_declares_its_own_secrets():
    optional = {"mqtt_user", "mqtt_password", "other"}
    assert declarations.collect_declarations([], {})["orc"].secrets.keys() == {field.name for field in fields(m.Secrets)} - optional


def test_registry_merges_declared_secrets():
    first, second = (declarations.Declaration(secrets={name: str}) for name in ("A_KEY", "B_KEY"))
    assert declarations.build_registry({"first": first, "second": second}, {}).secrets == {"A_KEY": str, "B_KEY": str}


def test_web_address_uses_plugin_short_name():
    declared = declarations.Declaration(blueprints={"jobs": None})
    assert declarations.build_registry({"extras.travel": declared}, {}).blueprints == [("travel", "jobs", None)]
