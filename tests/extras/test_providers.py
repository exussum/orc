from pathlib import Path

import orc_extras
import pytest
from orc_engine import cast

from orc.kernel.declarations import collect_declarations
from tests.harness import PLUGINS

EXTRAS = Path(orc_extras.__file__).parent
CONFIGS = {f"orc_extras/{path.stem}": path.read_text() for path in PLUGINS.glob("*.ccfg")}
STUBS = [path.relative_to(EXTRAS) for path in sorted(EXTRAS.glob("*/dal/**/stub.py"))]


@pytest.mark.parametrize("stub", STUBS, ids=[str(stub) for stub in STUBS])
def test_stub_is_for_a_declared_service(stub):
    plugin = cast.module(f"orc_extras.{stub.parts[0]}")
    declared = collect_declarations([plugin], CONFIGS).services[plugin.__name__]
    services = [Path(service.__file__).parent for service in declared()]
    assert EXTRAS / stub.parent in services
