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
    """A throwaway plugin module exposing a declare(declarations) hook."""
    mod = ModuleType("fake_plugin_pkg")
    mod.calls = []

    def declare(declarations):
        mod.calls.append(1)
        declarations.declare(button_labels={"Fake": "Run {device}"})

    mod.declare = declare
    return mod


def test_collect_calls_declare_hook(fake_plugin):
    builder = declarations.collect_declarations([fake_plugin], {})
    assert builder.build({}).button_labels["Fake"] == "Run {device}"


def test_collect_dedupes_module(fake_plugin):
    declarations.collect_declarations([fake_plugin, fake_plugin], {})
    assert fake_plugin.calls == [1]


def test_collect_skips_core_modules():
    from orc import plugins as core_plugins

    builder = declarations.collect_declarations([core_plugins], {})
    assert builder.button_labels == {}


def test_setup_hooks_run_and_dedupe():
    calls = []

    def hook():
        calls.append(1)

    builder = declarations.Declarations()
    builder.declare(setup=[hook])
    builder.declare(setup=[hook])  # identity dedupe -> registered once
    assert builder.setup_hooks.count(hook) == 1
    for h in builder.build({}).setup_hooks:
        h()
    assert calls == [1]


def test_orc_declares_its_own_secrets():
    optional = {"mqtt_user", "mqtt_password", "other"}
    assert declarations.collect_declarations([], {}).secrets.keys() == {field.name for field in fields(m.Secrets)} - optional


def test_declared_secrets_merge_into_registry():
    builder = declarations.Declarations()
    builder.declare(secrets={"A_KEY": str})
    builder.declare(secrets={"B_KEY": int})
    assert builder.build({}).secrets == {"A_KEY": str, "B_KEY": int}
