import tempfile
from pathlib import Path

import orc_extras
import pytest
from orc_engine import cast

from orc.kernel.declarations import collect_declarations
from orc.kernel.loader import parse_config, use_stubs
from tests.harness import HOUSE, PLUGINS

EXTRAS = Path(orc_extras.__file__).parent
CONFIGS = {f"orc_extras/{path.stem}": path.read_text() for path in PLUGINS.glob("*.ccfg")}
STUBS = [path.relative_to(EXTRAS) for path in sorted(EXTRAS.glob("*/dal/**/stub.py"))]


@pytest.mark.parametrize("stub", STUBS, ids=[str(stub) for stub in STUBS])
def test_stub_is_for_a_declared_service(stub):
    plugin = cast.module(f"orc_extras.{stub.parts[0]}")
    declared = collect_declarations([plugin], CONFIGS)[plugin.__name__].services
    services = [Path(service.__file__).parent for service in declared()]
    assert EXTRAS / stub.parent in services


def test_stubs_cover_every_service(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    plugins = [cast.module(f"orc_extras.{name}") for name in sorted({stub.parts[0] for stub in STUBS})]
    parsed = parse_config((HOUSE / "config.ccfg").read_text())
    use_stubs(parsed, collect_declarations(plugins, CONFIGS))
    used = {Path(module.__file__).stem for modules in parsed.providers.values() for module in modules.values()}
    assert (len(parsed.providers), used) == (len(plugins) + 1, {"stub"})
