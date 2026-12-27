import subprocess
import sys

import pytest

from tests.harness import FIXTURES

CONFIG = FIXTURES / "sim"
MAIN = "from orc.interfaces import sim; sim.main()"
CASES = sorted((FIXTURES / "sim_cases").glob("*.ccfg"))  # state files; the .txt beside each is what orc-sim prints
STATE = """\
at 2024-01-01 12:00
weather sunny 40
now set AC.BEDROOM off
now says Sensor.HALL motion inactive
now says Sensor.DOOR contact closed
now says Sensor.ROOM temperature 70
now says Sensor.ROOM humidity 40
"""


@pytest.fixture
def sim(tmp_path, monkeypatch):
    """Runs orc-sim on a state file with this text: its exit code, what it printed, and its errors."""
    monkeypatch.delenv("ORC_QUIET_STUBS")  # as it is for a user

    def run(text, code=MAIN, config=CONFIG):
        file = tmp_path / "state.ccfg"
        file.write_text(text)
        done = subprocess.run([sys.executable, "-c", code, file, "--config", config], capture_output=True, text=True)
        return done.returncode, done.stdout, done.stderr.replace(f"{tmp_path}/", "")

    return run


def printed(result):
    code, out, err = result
    assert (code, err) == (0, "")
    return out


def error(result):
    code, out, err = result
    assert (code, out) == (1, "")
    return err.rstrip("\n")


@pytest.mark.parametrize("case", CASES, ids=[case.stem for case in CASES])
def test_prints(sim, case):
    assert printed(sim(case.read_text())) == case.with_suffix(".txt").read_text()


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("at 2024-01-01 noonish", "Invalid isoformat string: '2024-01-01 noonish'"),
        ("weather rainy 40", "'rainy' is not one of cloudy, sunny"),
        ("weather sunny warm", "could not convert string to float: 'warm'"),
        ("home Zed", "'Zed' is not one of Ann, Bo"),
        ("theme party", "'party' is not one of day off, work day"),
        ("now says Sensor.HALL motion maybe", "'maybe' is not one of active, inactive"),
        ("now says Sensor.HALL smoke 1", "'smoke' is not one of battery, contact, humidity, motion, temperature"),
        ("now says Light.LAMP motion active", "'Light' is not one of Button, Leak, Sensor"),
        ("now set AC.BEDROOM 30", "AC devices take an ac:mode[:fan[:temp]] command, 'on', or 'off', got 30"),
        ("then set Light.LAMP 200", "200 is over 100"),
        ("then set Light.NOPE on", "Unknown Light device 'NOPE': expected one of ['DEN', 'LAMP', 'LOOP']"),
        ("then set Sensor.HALL on", "'Sensor' is not one of AC, Chromecast, Light, USB"),
        ("then set USB.DESK playing", "USB.DESK cannot be set to playing"),
        ("then set Chromecast.KITCHEN on", "Chromecast.KITCHEN cannot be set to on"),
        ("then says Button.REMOTE squeezed 1", "'squeezed' is not one of battery, doubleTapped, held, pushed, released"),
        ("then says Leak.SINK state damp", "'damp' is not one of alert, normal"),
        ("then run DOGGO", "'DOGGO' is not one of AD_HOC_LAMP, ROUTINE_RESET, ROUTINE_SUN"),
    ],
)
def test_mistake_is_named_by_its_line(sim, line, message):
    assert error(sim(f"{STATE}{line}\n")) == f"state.ccfg: line 8: {message}"


def test_unknown_line_is_named(sim):
    assert error(sim(f"{STATE}then hello\n")).startswith("state.ccfg: line 8: then ['hello'] does not match")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "one at line is required, got 0"),
        ("at 2024-01-01 12:00\n", "one weather line is required, got 0"),
        ("at 2024-01-01 12:00\nweather sunny 40\n", "a now line is required for Sensor.HALL, Sensor.DOOR, Sensor.ROOM, AC.BEDROOM"),
        (f"{STATE}weather cloudy 40\n", "one weather line is required, got 2"),
    ],
)
def test_missing_or_repeated_line_is_named(sim, text, message):
    assert error(sim(text)) == f"state.ccfg: {message}"


def test_rule_within_its_cooldown_is_an_error(sim):
    message = "step 2: a rule tried to set Light.LOOP to off again within its 10 second cooldown; orc would skip it"
    assert error(sim(f"{STATE}then run AD_HOC_LAMP\nthen set Light.LOOP on\n")) == message


def test_rule_on_every_report_may_be_held_back(sim):
    swings = "".join(f"then says Sensor.ROOM temperature {value}\n" for value in (85, 70, 86))
    assert printed(sim(STATE + swings)).count("set    AC.BEDROOM ac:cool:low:75") == 1


def test_rule_with_its_if_unmet_may_be_held_back(sim):
    moves = "".join(f"then says Sensor.DOOR contact {value}\n" for value in ("open", "closed", "open", "closed"))
    assert printed(sim(STATE + moves)).count("set    Light.DEN on") == 1


def test_checking_a_held_rule_changes_nothing(sim):
    opens = "".join(
        f"then says Sensor.ROOM temperature {value}\nthen says Sensor.DOOR contact closed\nthen says Sensor.DOOR contact open\n"
        for value in (70, 85, 70, 85)  # it runs at the first 85, then its cooldown holds it back
    )
    assert printed(sim(STATE + opens)).count("set    Light.LAMP on") == 1


def test_one_line_can_set_several_lights(sim):
    lines = ["log    den switch: off → on", "log    lamp switch: off → on", "queued 12:10 Lamp on too long"]
    assert sorted(printed(sim(f"{STATE}then set '{{Light.LAMP, Light.DEN}}' on\n")).splitlines()) == lines


def test_missing_config_is_named(sim, tmp_path):
    assert error(sim(STATE, config=tmp_path)) == "config.ccfg: no such file or directory"


def test_orc_does_not_load_sim(sim):
    code = "import sys, orc.interfaces.runner; print({'time_machine', 'orc.simulation'} & sys.modules.keys())"
    assert printed(sim(STATE, code=code)) == "set()\n"


def test_every_service_becomes_its_stub(sim):
    backends = "*config.providers, *(plugin.backend for plugin in config.plugins)"
    code = f"{MAIN}; from orc import config; print(*(module.__name__ for module in [{backends}] if module))"
    services = printed(sim(STATE, code=code)).splitlines()[-1].split()
    assert [name for name in services if not name.endswith(".stub")] == []


@pytest.mark.parametrize(
    ("attempt", "tried"),
    [
        ("socket.create_connection(('127.0.0.1', 9))", "socket.getaddrinfo (9, 0, 1, 0)"),
        ("socket.gethostbyname('orc.example')", "socket.gethostbyname ()"),
        ("socket.socket(type=socket.SOCK_DGRAM).sendto(b'', ('127.0.0.1', 9))", "socket.sendto (('127.0.0.1', 9),)"),
    ],
)
def test_network_is_blocked(sim, attempt, tried):
    code, _, err = sim(STATE, code=f"import socket\n{MAIN}\n{attempt}")
    assert code == 1
    assert err.splitlines()[-1] == f"RuntimeError: orc-sim opens no connections, but something tried to: {tried}"
