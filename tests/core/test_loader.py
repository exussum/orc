import re
import tempfile
from datetime import UTC, time, timedelta
from functools import cache
from types import SimpleNamespace

import example
import pytest
from example.dal.bar import globex
from example.dal.foo import acme
from example.dal.foo import stub as foo_stub
from orc_engine import cast, engine
from orc_engine import model as em

from orc import model as m
from orc.dal.audio import pyaudio
from orc.dal.blaster import broadlink
from orc.dal.chromecast import pychromecast
from orc.dal.holiday import polygon
from orc.dal.hub import hubitat
from orc.dal.interfaces import Services
from orc.dal.push import webpush
from orc.dal.secrets import bws
from orc.dal.secrets import stub as secrets_stub
from orc.dal.weather import open_meteo
from orc.kernel import loader
from orc.kernel.declarations import collect_declarations
from orc.kernel.loader import CONFIG_VERSION, ConfigError, parse_config, validate
from tests.harness import LOADER, plugin_config

_PARSE_ERRORS = [
    ("device_type_not_defined", "name 'Foo' is not defined — device types must be defined and sealed first"),
    ("unknown_device_member", "Unknown Foo device 'B': expected one of ['A']"),
    ("device_expression_syntax_error", "'(' was never closed"),
    ("add_before_define", "Unknown device type 'Foo'"),
    ("add_after_seal", "Device type 'Foo' is already sealed"),
    ("unsealed_at_end", "Device types defined but never sealed: ['Foo']"),
    ("duplicate_member_names", "Duplicate names in 'Foo': {'A'}"),
    ("duplicate_device_ids", "Duplicate device id in 'Foo': {'h'}"),
    ("invalid_state", "Invalid state 'wibble'"),
    ("invalid_ac_command", "Invalid AC command 'chill:low:75'"),
    ("invalid_hue", "Invalid colour '8'"),
    ("invalid_ct", "Invalid colour temperature 'warm'"),
    ("hue_with_level", "Invalid colour '8:87:60'"),
    ("invalid_ct_level", "Invalid colour temperature '3000:101'"),
    ("ac_command_non_ac", "AC command cool:low:75 applies only to AC devices, got 'Foo.A'"),
    ("mixed_ac_set", "AC devices take their own line, got '{Light.LAMP, AC.UNIT}'"),
    ("ac_device_bad_state", "AC devices take an ac:mode[:fan[:temp]] command, 'on', or 'off', got 'stop'"),
    ("room_non_light", "Room 'R' takes only Light devices, got ['Chromecast'] in 'Chromecast.CC'"),
    ("invalid_delay", "invalid literal for int() with base 10: 'soon'"),
    ("invalid_snapshot", "invalid literal for int() with base 10: 'lots'"),
    ("invalid_section", "Invalid parameter section='weird'"),
    ("time_not_hh_mm", "Invalid time 'noon'"),
    ("time_out_of_range", "Invalid time '25:00'"),
    ("button_stripe_sunrise", "Invalid time 'sunrise'"),
    ("plugin_import_failure", "Cannot load module 'not.a.module'"),
    ("theme_unknown_routine", "Unknown routine 'OTHER'"),
    ("append_unknown_routine", "Unknown routine 'R'"),
    ("unknown_trigger", "Unknown person 'NOPE'"),
    ("append_unknown_ad_hoc", "Unknown ad-hoc routine 'AD_HOC_X'"),
    ("invalid_button_event", "Invalid button event 'clicked'"),
    ("non_numeric_button", "invalid literal for int() with base 10: 'one'"),
    ("command_duplicate", "Command 'X' is already defined"),
    ("ad_hoc_duplicate", "Ad-hoc routine 'AD_HOC_X' is already defined"),
    ("routine_duplicate", "Routine 'R' is already defined"),
    ("command_append_unknown", "Unknown command 'X'"),
    ("include_unknown_command", "Unknown command 'NOPE'"),
    ("include_leaves_nothing", "Include 'X - Light' leaves no commands"),
    ("include_bad_syntax", "Invalid include 'X + Light.B'"),
    ("provider_import_failure", "line 1: Cannot load module 'example.dal.foo.acne'"),
]

_SERVICE_ERRORS = [
    ("provider_unknown_service", "Unknown orc service 'wether' in provider line: expected one of ('secrets', 'weather',"),
    ("provider_unknown_plugin_service", "Unknown example service 'fo' in provider line: expected one of ('foo', 'bar')"),
    ("provider_plugin_not_loaded", "No plugin line loads 'example', or it has no services: expected one of ('orc',)"),
]


@pytest.mark.parametrize(
    "person, weather, expected",
    [
        (None, None, em.And()),
        ("SYSTEM", None, em.Always()),
        ("ANYONE", None, m.Anyone()),
        (None, "SUNNY", m.Weather(m.WeatherCondition.SUNNY)),
        ("alice", None, m.Present("alice")),
    ],
)
def test_condition(person, weather, expected):
    assert _condition(person, weather) == expected


def test_condition_holds_against_world():
    world = {m.AnyoneSubject(): True, m.PersonSubject("bob"): False}
    seen = engine.Runtime(UTC).world(world.__getitem__)
    assert _condition("ANYONE").holds(seen)
    assert not _condition("bob").holds(seen)


@cache
def parse(case):
    return parse_config((LOADER / f"{case}.ccfg").read_text())


def services(case):
    declared = collect_declarations(parse(case).plugin_modules, plugin_config(example, "example"))
    return loader.pick_services(declared, parse(case).providers)


def parse_with_services(case):
    return SimpleNamespace(**vars(parse(case)), services=services(case))


@pytest.fixture
def on_stubs(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    parsed = parse_config((LOADER / "core.ccfg").read_text())
    loader.use_stubs(parsed, collect_declarations([], {}))
    return parsed


def test_stubs_leave_no_phone_to_scan(on_stubs):
    assert [(person.name, person.hosts) for person in on_stubs.person] == [("Alice", ())]


def test_stubs_leave_no_tag_to_scan(on_stubs):
    assert on_stubs.tag == []


def test_stubs_get_their_own_database(on_stubs, tmp_path):
    assert on_stubs.setting.jobs_db == str(tmp_path / "orc-stubs/jobs.sqlite")


def test_stubs_get_their_own_media(on_stubs, tmp_path):
    assert on_stubs.setting.media_dir == str(tmp_path / "orc-stubs/media")


def test_devs_build_enums_with_rooms():
    light = parse("core").enums["Light"]
    assert [e.name for e in light] == ["LAMP", "DESK"]
    assert light["LAMP"].room == "Bedroom"
    assert light["DESK"].room == m.UNASSIGNED_ROOM


def test_devs_without_zigbee_get_virtual_ids():
    parsed = parse("core")
    light = parsed.enums["Light"]
    assert len({light["LAMP"].value, light["DESK"].value}) == 2
    assert all(len(light[name].value) == 32 for name in ("LAMP", "DESK"))
    assert {light["LAMP"], light["DESK"]} <= parsed.virtual_devices


def test_devs_resolve_zigbee_ids():
    parsed = parse_config((LOADER / "core.ccfg").read_text(), zigbee_config={"h1": ("5", frozenset())})
    assert parsed.enums["Light"]["LAMP"].value == "5"
    assert parsed.enums["Light"]["LAMP"] not in parsed.virtual_devices


def test_dev_defines_and_seals_in_one_line():
    chromecast = parse("core").enums["Chromecast"]
    assert chromecast["CC"].value == "host3"
    assert chromecast["CC"].room == "Living"


def test_routines_append_devs_and_triggers():
    parsed = parse("core")
    light, cc = parsed.enums["Light"], parsed.enums["Chromecast"]["CC"]
    assert parsed.routine["ROUTINE_RESET"].name == "Reset"
    assert parsed.routine["ROUTINE_RESET"].commands == (
        em.Command(m.Devices(light), "off", tag=em.Always()),
        em.Command(m.Devices(cc), "stop", tag=em.And()),
    )


def test_routine_skip_replay_flag():
    routines = parse("core").routine
    assert m.SKIP_REPLAY_TAG in routines["ROUTINE_MEETING"].tags
    assert m.SKIP_REPLAY_TAG not in routines["ROUTINE_RESET"].tags


def test_themes_sched_routines():
    themes = parse("core").theme
    assert [(e.when, e.routine.name) for e in themes["work day"].entries] == [(time(1, 0), "Reset")]
    assert [(e.when, e.routine.name) for e in themes["day off"].entries] == [(m.SUNSET, "Welcome")]


def test_rooms_collect_member_states():
    parsed = parse("core")
    assert parsed.room["Bedroom"].commands == (em.Command(m.Devices(parsed.enums["Light"]["LAMP"]), "on"),)


def test_settings_typed_and_defaulted():
    settings = parse("core").setting
    assert settings.lat == 40.7143
    assert settings.mqtt_host == "hub.test"
    assert settings.http_timeout == 5
    assert str(settings.tz) == "America/New_York"


_VALIDATE_ERRORS = [
    (
        "validate_missing_settings",
        "Missing required settings: base_url, lan_domain, jobs_db, media_dir, lat, long, broadlink_codes, mqtt_host, "
        "warning_device, attention_device, emergency_device, emergency_routine",
    ),
    ("validate_empty_setting", "Missing required settings: mqtt_host"),
    ("validate_unknown_emergency_routine", r"Unknown routine 'ROUTINE_EMERGENCY': expected one of \('ROUTINE_RESET', 'ROUTINE_DEFAULT'\)"),
    ("validate_missing_routines", "Missing required routines: ROUTINE_DEFAULT, ROUTINE_RESET"),
    ("validate_polar_sun_times", "Latitude 70.0 has days without a sunrise or sunset: Welcome"),
    ("validate_missing_themes", "Missing required themes: day off, work day"),
    ("validate_missing_reset_name", "Missing required routine names: Reset"),
    ("tag_unknown_person", "Unknown person 'Bob' in tag line"),
    ("presence_device_unknown", "Unknown person 'zach' for Presence device 'ZACH'"),
    ("validate_push_http", "needs https://, got 'http://orc.test'"),
    ("button_unknown_id", "Unknown scene button 'AD_HOC_X'"),
]


@pytest.mark.parametrize("case, error", _VALIDATE_ERRORS, ids=[case for case, _ in _VALIDATE_ERRORS])
def test_validate_rejects(case, error):
    with pytest.raises(ConfigError, match=error):
        validate(parse_with_services(case))


def test_validate_accepts_complete_cfg():
    parsed = parse_with_services("core")
    parsed.services = services("provider")
    validate(parsed)


def test_tag_lines_parse():
    assert parse("core").tag == [m.BleTag("Alice", "Alice Tag")]


def test_validate_accepts_presence_device():
    validate(parse_with_services("presence_device"))


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        ({"PLUGIN_KEY": "ab" * 32}, {}),
        ({"PLUGIN_KEY": "abcd"}, {"PLUGIN_KEY": "expected hex32"}),
        ({"PLUGIN_KEY": ""}, {"PLUGIN_KEY": "not set"}),
        ({}, {"PLUGIN_KEY": "not set"}),
    ],
)
def test_check_secrets(other, expected):
    assert loader.check_secrets(m.Secrets(other=other), {"PLUGIN_KEY": cast.hex32}) == expected


def test_check_secrets_reads_typed_fields():
    assert loader.check_secrets(m.Secrets(vapid_private_key="short"), {"vapid_private_key": cast.key32}) == {
        "vapid_private_key": "expected key32"
    }


@pytest.mark.parametrize(
    ("shape", "value", "ok"),
    [
        (cast.uuid, "6b6a9c2e-1c1c-4c2a-9c4a-1e1f1a1b1c1d", True),
        (cast.uuid, "not-a-uuid", False),
        (cast.url, "https://example.com/holidays.json", True),
        (cast.url, "example.com/holidays.json", False),
        (cast.key32, "A" * 43, True),
        (cast.key32, "AAAA", False),
        (cast.key32, "not base64!", False),
        (cast.hex32, "ab" * 32, True),
        (cast.hex32, "abcd", False),
        (cast.pem_cert, secrets_stub.fetch_secrets().other["X_CERT"], True),
        (cast.pem_cert, "junk", False),
        (cast.pem_key, secrets_stub.fetch_secrets().other["X_KEY"], True),
        (cast.pem_key, "junk", False),
    ],
)
def test_secret_casts(shape, value, ok):
    if ok:
        shape(value)
    else:
        with pytest.raises(ValueError):
            shape(value)


def test_ad_hoc_define_inline_first_item():
    parsed = parse("core")
    silence = parsed.ad_hoc["AD_HOC_SILENCE"]
    assert silence.commands == (em.Command(m.Devices(parsed.enums["Chromecast"]["CC"]), "stop"),)
    assert silence.reset is False
    assert silence.section is None


def test_ad_hoc_delay():
    dog = parse("core").ad_hoc["AD_HOC_DOG"]
    assert dog.delay == timedelta(minutes=7)
    assert dog.reset is True


def test_routines_accept_ac_cmds():
    parsed = parse("ac_routine")
    assert [c.value for c in parsed.routine["R_AC"].commands] == [
        m.AcState(m.ON, m.AcMode.COOL, "low", temperature=75),
        m.AcState(power=m.OFF),
    ]


def test_lights_accept_color_tokens():
    parsed = parse("light_color")
    states = {name: cfg.commands[0].value for name, cfg in parsed.ad_hoc.items()}
    assert states == {
        "AD_HOC_WARM": m.LightState(switch=m.ON, color_temperature=3000, color_mode=m.ColorMode.CT),
        "AD_HOC_DIM": m.LightState(switch=m.ON, color_temperature=2700, color_mode=m.ColorMode.CT),
        "AD_HOC_AMBER": m.LightState(switch=m.ON, hue=8, saturation=87, color_mode=m.ColorMode.RGB),
        "AD_HOC_PINK": m.LightState(switch=m.ON, hue=92, saturation=40, color_mode=m.ColorMode.RGB),
        "AD_HOC_DARK": m.LightState(switch=m.OFF),
        "AD_HOC_FULL": m.LightState(switch=m.ON, level=100, color_temperature=3000, color_mode=m.ColorMode.CT),
    }


def test_state_youtube_ids_stay_strings():
    parsed = parse("youtube_state")
    states = {name: cfg.commands[0].value for name, cfg in parsed.ad_hoc.items()}
    assert states == {"AD_HOC_MUSIC": "dQw4w9WgXcQ", "AD_HOC_NUMBERS": "12345678901", "AD_HOC_VOLUME": 40}


def test_ad_hoc_append_extends_items():
    parsed = parse("core")
    assert parsed.ad_hoc["AD_HOC_ALL_LIGHTS_OFF"].commands == (
        em.Command(m.Devices(parsed.enums["Light"]), "off"),
        em.Command(m.Devices(parsed.enums["Chromecast"]["CC"]), "stop"),
    )


def test_remote_repeats_dev_with_ditto():
    parsed = parse("core")
    remote = parsed.enums["Button"]["REMOTE"]
    assert parsed.remote == (
        m.Remote(remote, 1, "pushed", "AD_HOC_ALL_LIGHTS_OFF"),
        m.Remote(remote, 1, "held", "AD_HOC_SILENCE"),
    )


def test_buttons_carry_group_and_stripe():
    assert parse("core").button == (("AD_HOC_DOG", "media", time(21, 0), time(23, 59)),)


def test_person_becomes_known_trigger():
    parsed = parse("core")
    assert parsed.person == (m.Person("Alice", (m.Host("host9", "aa:bb"),)),)
    assert parsed.routine["ROUTINE_DEFAULT"].commands[-1].tag == m.Present("Alice")


def test_plugin_cmd_imports_callable():
    from orc import plugins as core_plugins

    plugin = next(p for p in parse("core").plugins if p.name == "Test Light")
    assert plugin.func is core_plugins.light_test
    assert plugin.section == "device"
    assert plugin.icon == "tv"
    assert plugin.delay == timedelta()


def test_include_copies_steps_before_def():
    parsed = parse("command_include")
    light, cc = parsed.enums["Light"], parsed.enums["Chromecast"]["CC"]
    night = (
        em.Command(m.Devices((light["A"], light["B"])), 1),
        em.Command(m.Devices(light["C"]), "on"),
        em.Command(m.Devices(cc), "stop"),
    )
    expected = (*night, em.Command(m.Devices(light["C"]), 5))
    assert [(set(c.subject.all()), c.value) for c in parsed.ad_hoc["AD_HOC_ALL"].commands] == [
        (set(c.subject.all()), c.value) for c in expected
    ]


def test_include_minus_drops_devs_and_empty_steps():
    parsed = parse("command_include")
    light, cc = parsed.enums["Light"], parsed.enums["Chromecast"]["CC"]
    assert parsed.ad_hoc["AD_HOC_MINUS"].commands == (
        em.Command(m.Devices((light["B"],)), 1),
        em.Command(m.Devices(light["C"]), "on"),
        em.Command(m.Devices(cc), "stop"),
    )


def test_routine_include_tags_each_step():
    steps = parse("command_include").routine["R"].steps
    assert [s.condition for s in steps] == [em.Always()] * 3 + [em.And()]
    assert all(s.command.tag == s.condition for s in steps)


@pytest.mark.parametrize("case, error", _PARSE_ERRORS, ids=[case for case, _ in _PARSE_ERRORS])
def test_parse_error(case, error):
    with pytest.raises(ConfigError, match=re.escape(error)):
        parse(case)


def test_provider_imports_backends():
    from orc.dal.audio import stub as audio_stub
    from orc.dal.blaster import stub as blaster_stub
    from orc.dal.chromecast import stub as chromecast_stub
    from orc.dal.holiday import stub as holiday_stub
    from orc.dal.hub import stub as hub_stub
    from orc.dal.secrets import stub as secrets_stub
    from orc.dal.weather import stub as weather_stub

    providers = services("provider")[Services]
    assert providers.secrets is secrets_stub
    assert providers.weather is weather_stub
    assert providers.holiday is holiday_stub
    assert providers.chromecast is chromecast_stub
    assert providers.blaster is blaster_stub
    assert providers.hub is hub_stub
    assert providers.audio is audio_stub


def test_unnamed_providers_default_real():
    provider = services("core")[Services]
    assert provider.secrets is bws
    assert provider.weather is open_meteo
    assert provider.holiday is polygon
    assert provider.chromecast is pychromecast
    assert provider.blaster is broadlink
    assert provider.hub is hubitat
    assert provider.audio is pyaudio
    assert provider.push is webpush


@pytest.mark.parametrize("case, error", _SERVICE_ERRORS, ids=[case for case, _ in _SERVICE_ERRORS])
def test_provider_line_error(case, error):
    with pytest.raises(ConfigError, match=re.escape(error)):
        services(case)


def test_plugin_services_default_to_real():
    assert services("provider_plugin_defaults")[example.Services] == example.Services(foo=acme, bar=globex)


@pytest.mark.parametrize("case", ["provider_plugin_service", "provider_before_its_plugin"])
def test_provider_line_picks_a_plugin_service(case):
    assert services(case)[example.Services] == example.Services(foo=foo_stub, bar=globex)


def _condition(person=None, weather=None):
    return loader._condition({"person": {"alice": None, "bob": None}}, SimpleNamespace(trigger_person=person, trigger_weather=weather))


def test_validate_requires_version():
    with pytest.raises(ConfigError, match=f"Missing required line: version {CONFIG_VERSION}"):
        validate(parse_config(""))


def test_version_accepted():
    assert parse_config(f"version {CONFIG_VERSION}").version == CONFIG_VERSION


@pytest.mark.parametrize("text", ["version 99", "version 4\nversion 4", "version abc"])
def test_version_rejected(text):
    with pytest.raises(ConfigError):
        parse_config(text)
