import sys

import pytest
from command_cfg import ConfigError
from orc_extras.sim import cli

from tests.harness import FIXTURES, SCENARIOS

START = "start 2024-01-01 12:00-05:00\n"


@pytest.mark.parametrize(("name", "code"), [("day", 0), ("failed_checks", 1)])
def test_state_file_prints_as_expected(monkeypatch, capsys, name, code):
    state = FIXTURES / "sim" / f"{name}.ccfg"
    monkeypatch.setattr(sys, "argv", ["orc-sim", str(state), str(SCENARIOS)])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert capsys.readouterr().out == state.with_suffix(".txt").read_text()
    assert stopped.value.code == code


@pytest.mark.parametrize(
    ("text", "error"),
    [
        (START + START, "line 2: only one start line"),
        ("check Light off\n" + START, "line 1: check goes below start"),
    ],
)
def test_misplaced_line_is_rejected(text, error):
    with pytest.raises(ConfigError, match=error):
        cli.Parse(text)
