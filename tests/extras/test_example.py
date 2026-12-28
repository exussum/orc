import example
import pytest
from example import model as m
from example.dal.bar import stub as bar_stub
from example.dal.foo import stub as foo_stub
from orc_engine import cast

from orc.kernel.declarations import Declarations
from tests.harness import plugin_config


def test_example_declares_cfg_keys():
    builder = Declarations(plugin_configs=plugin_config(example, "example"))
    example.declare(builder)
    assert builder.secrets == {"FOO_KEY": str, "BAR_KEY": str}


def test_example_cfg_loads(ctx):
    ctx.plugin_state = {}
    ctx.config.secrets.other = {"FOO_KEY": "placeholder", "BAR_KEY": "placeholder"}
    ctx.config.plugin_configs = plugin_config(example, "example")
    ctx.config.services = {example.Services: example.Services(foo_stub, bar_stub)}
    example.setup(ctx)
    rt = ctx.plugin_state[example]
    assert rt.settings == m.Settings(
        cron="0 6 * * *",
        window_hours=6,
        foo_secret="FOO_KEY",
        bar_secret="BAR_KEY",
        http_timeout=120,
    )
    assert rt.widgets == [m.Widget("Alpha", 10), m.Widget("Beta", 20)]
    assert rt.zones == [
        m.Zone("Home", "123 Main St, Springfield"),
        m.Zone("Office", "500 Market St, Metropolis"),
        m.Zone("Villa", "9 Beach Rd, Seaside"),
    ]
    assert rt.foo is foo_stub
    assert rt.bar is bar_stub


@pytest.mark.parametrize(
    "path,func",
    [
        ("example.dal.foo.acme", "do_foo"),
        ("example.dal.foo.stub", "do_foo"),
        ("example.dal.bar.globex", "do_bar"),
        ("example.dal.bar.stub", "do_bar"),
    ],
)
def test_backends_resolve(path, func):
    assert callable(getattr(cast.module(path), func))
