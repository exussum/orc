from dataclasses import asdict
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from orc_extras import lg_ac
from orc_extras.lg_ac import api, web
from orc_extras.lg_ac import model as m
from orc_extras.lg_ac.dal import protocol
from orc_extras.lg_ac.dal.mqtt import stub
from orc_extras.lg_ac.dal.mqtt.thinq import Thinq

from orc import api as orc_api
from orc.collections import LockedDict
from orc.dal.broker import stub as hub
from orc.interfaces import inbound
from orc.interfaces.web import OrcFlask
from orc.model import OFF, ON, AcMode, AcState, Device, DeviceState, DeviceStatus, Source, Status
from tests.harness import AC

MODEL = "WIN_056905_WW"
DEVICE_ID = AC.BEDROOM.value
UNIT = AC.BEDROOM
FM = protocol.load_fieldmap(MODEL)
assert FM is not None


@pytest.fixture(scope="module")
def ca_pem():
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-ca")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime(2026, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2037, 1, 1, tzinfo=UTC))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    protocol.configure(cert_pem, key_pem)
    return cert_pem


@pytest.fixture(scope="module")
def device_csr():
    key = ec.generate_private_key(ec.SECP384R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "factory-name")])
    return x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, hashes.SHA256())


@pytest.mark.parametrize(
    ("value", "length"),
    [(0x0, 0), (0xF, 0), (0x10, 1), (0xFF, 1), (0x100, 2), (0xFFFF, 2), (0x10000, 3)],
)
def test_tlv_field_picks_smallest_length(value, length):
    assert m.TLVField.of(0x1F7, value).length == length


def test_dissect_round_trips_encoded_fields():
    fields = [m.TLVField.of(0x1F7, 1), m.TLVField.of(0x1FE, 44), m.TLVField.of(0x1F5, 0x123)]
    packet = protocol.dissect(m.DissectedPacket(fields=fields).rebuild())
    assert packet.fields == fields
    assert packet.remainder == b""


def test_dissect_keeps_undecodable_tail():
    whole = m.TLVField.of(0x1F7, 1).encode()
    truncated = m.TLVField.of(0x1FE, 0x1234).encode()[:-1]
    packet = protocol.dissect(whole + truncated)
    assert packet.fields == [m.TLVField.of(0x1F7, 1)]
    assert packet.remainder == truncated


def test_crc16_is_xmodem():
    assert protocol._crc16(b"123456789") == 0x31C3


def test_build_query_frames_tlv_with_crc():
    frame = protocol.build_query(protocol.Query.VALUES)
    body = frame[2:-2]
    tlv = m.TLVField.of(0x1F5, protocol.Query.VALUES).encode()
    assert frame[:2] == b"\x01\x01"
    assert body == bytes([0x04, 0x00, 0x00, 0x00, 0x65, 2, 2, 1, len(tlv)]) + tlv
    assert frame[-2:] == bytes([protocol._crc16(body) >> 8, protocol._crc16(body) & 0xFF])


def _device_frame(tlv: bytes, marker: int = 0x87) -> bytes:
    return b"\x00\x00" + bytes([0x04, 0x00, 0x00, 0x00, marker, 0x02, 0x01, 0, len(tlv)]) + tlv + b"\x00\x00"


def test_frame_tlv_parses_dev_frame():
    tlv = m.TLVField.of(0x1F7, 1).encode() + m.TLVField.of(0x1FE, 44).encode()
    packet = protocol.frame_tlv(_device_frame(tlv))
    assert packet is not None
    assert packet.fields == [m.TLVField.of(0x1F7, 1), m.TLVField.of(0x1FE, 44)]


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("too short", b"\x00" * 12),
        ("wrong marker", _device_frame(m.TLVField.of(0x1F7, 1).encode(), marker=0x11)),
        ("wrong length byte", _device_frame(m.TLVField.of(0x1F7, 1).encode()) + b"\x00"),
    ],
)
def test_frame_tlv_rejects_malformed_frames(name, payload):
    assert protocol.frame_tlv(payload) is None


def test_load_fieldmap_handles_unknown_models():
    assert protocol.load_fieldmap("WIN_000000_XX") is None
    assert protocol.load_fieldmap(MODEL) is FM


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        (
            {FM.power: 1, FM.mode: 0, FM.fan: 2, FM.current_temp: 50, FM.target_temp: 44},
            AcState("on", "cool", "low", 72, current_temperature=77),
        ),
        ({FM.power: 0, FM.mode: 0}, AcState("off", "cool")),
        ({FM.power: 1, FM.mode: 99, FM.fan: 99}, AcState("on", None, None)),
        ({}, AcState()),
    ],
)
def test_state_from_raw(raw, state):
    assert vars(protocol.state_from_raw(FM, raw)) == vars(state)


@pytest.mark.parametrize(
    ("values", "fields"),
    [
        ({"power": "on"}, [("power", 1)]),
        ({"power": "off"}, [("power", 0)]),
        ({"mode": "off"}, [("power", 0)]),
        ({"mode": "cool"}, [("power", 1), ("mode", 0)]),
        ({"fan_mode": "high"}, [("fan", 6)]),
        ({"temperature": 22}, [("target_temp", 44)]),
        ({"temperature": 35}, [("target_temp", 60)]),
        ({"temperature": 10}, [("target_temp", 32)]),
    ],
)
def test_encode_cmd_maps_values_to_tlv(values, fields):
    packet = protocol.dissect(protocol.encode_command(FM, values))
    assert [(f.type_id, f.value) for f in packet.fields] == [(getattr(FM, name), value) for name, value in fields]


def test_encode_cmd_rejects_unknown_fields():
    with pytest.raises(KeyError):
        protocol.encode_command(FM, {"swing": 1})


def test_build_cmd_round_trips_codec():
    frame = protocol.build_command(FM, {"mode": "cool", "fan_mode": "low", "temperature": 22})
    body = frame[2:-2]
    assert frame[:2] == b"\x01\x01"
    assert body[:9] == bytes([0x04, 0x00, 0x00, 0x00, 0x65, 2, 1, 1, len(body) - 9])
    raw = {f.type_id: f.value for f in protocol.dissect(body[9:]).fields}
    assert protocol.state_from_raw(FM, raw) == AcState("on", "cool", "low", temperature=72)


def test_route_advertises_api_and_mqtt_servers():
    assert protocol.route("common.lgthinq.com", 443, "10.0.0.5", 8883) == {
        "resultCode": "0000",
        "result": {"apiServer": "https://common.lgthinq.com", "mqttServer": "ssl://10.0.0.5:8883"},
    }


def test_deploy_echoes_requested_phase():
    payload = protocol.deploy(DEVICE_ID, 7, "preDeploy")
    assert payload["did"] == DEVICE_ID
    assert payload["mid"] == 7
    assert payload["data"]["provisioningType"] == "preDeploy"
    assert payload["data"]["appInfo"]["publication"]["message"] == f"clip/message/devices/{DEVICE_ID}"


def test_ca_requires_configure(monkeypatch):
    monkeypatch.setattr(protocol, "_ca", None)
    with pytest.raises(RuntimeError):
        protocol.ca()


def test_configure_rejects_non_rsa_keys(ca_pem):
    key = ec.generate_private_key(ec.SECP384R1())
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())
    with pytest.raises(TypeError):
        protocol.configure(ca_pem, key_pem)


@pytest.mark.parametrize("encoding", [serialization.Encoding.PEM, serialization.Encoding.DER])
def test_sign_dev_csr_issues_client_cert(ca_pem, device_csr, encoding):
    signed = protocol.sign_device_csr(device_csr.public_bytes(encoding), DEVICE_ID)
    cert = x509.load_pem_x509_certificate(signed)
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == DEVICE_ID
    assert cert.issuer == x509.load_pem_x509_certificate(ca_pem).subject
    assert cert.public_key() == device_csr.public_key()
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.CLIENT_AUTH in eku


@pytest.fixture(autouse=True)
def reset_thinq_stub():
    stub.reset()


@pytest.fixture
def web_ctx():
    return _ctx_with_acs(AC.BEDROOM)


@pytest.fixture
def flask_client(web_ctx):
    app = OrcFlask(__name__)
    app.orc = web_ctx
    app.register_blueprint(web.lg_ac_bp)
    return app.test_client()


def test_route_endpoint_resolves_broker_ip(flask_client, monkeypatch):
    monkeypatch.setattr(web.socket, "gethostbyname", lambda fqdn: {"orc.local": "10.0.0.5"}[fqdn])
    assert flask_client.get("/route").get_json() == protocol.route("common.lgthinq.com", 443, "10.0.0.5", 8883)


def test_route_cert_serves_ca(flask_client, ca_pem):
    body = flask_client.get("/route/certificate?name=common-server").get_json()
    assert body["result"]["certificatePem"] == ca_pem.decode()


def test_route_cert_lists_names_without_one(flask_client):
    assert flask_client.get("/route/certificate").get_json() == {"resultCode": "0000", "result": ["common-server", "aws-iot"]}


def test_dev_cert_signs_posted_csr(flask_client, ca_pem, device_csr):
    csr_pem = device_csr.public_bytes(serialization.Encoding.PEM).decode()
    body = flask_client.post(f"/device/{DEVICE_ID}/certificate", json={"csr": csr_pem}).get_json()
    cert = x509.load_pem_x509_certificate(body["result"]["certificatePem"].encode())
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == DEVICE_ID


def test_state_endpoint_reports_dev(flask_client, web_ctx):
    _reported(web_ctx, AcState("on", "cool", "low", 22.0, current_temperature=25.0))
    assert flask_client.get(f"/state?device={DEVICE_ID}").get_json() == asdict(AcState("on", "cool", "low", 22.0, current_temperature=25.0))


def test_devices_endpoint_lists_only_acs(flask_client, web_ctx):
    _reported(web_ctx, AcState(power=ON))
    assert flask_client.get("/devices").get_json() == [DEVICE_ID]


def test_state_endpoint_errors_without_dev(flask_client, web_ctx):
    _reported(web_ctx, AcState(power=ON))
    assert flask_client.get("/state").get_json() == {"error": "no device"}


@pytest.mark.parametrize(
    ("body", "command"),
    [({"device": DEVICE_ID, "mode": "cool", "temperature": 72}, "cool:low:72"), ({"device": DEVICE_ID, "mode": "off"}, "off")],
)
def test_cmd_endpoint_runs_dev_cmd(flask_client, body, command, web_ctx):
    _reported(web_ctx, AcState("on", "dry", "low", 22.0, current_temperature=25.0))
    assert flask_client.post("/command", json=body).get_json() == {"status": "sent", "device": DEVICE_ID, "command": command}
    ((commands,), kwargs) = web_ctx.api.dispatch.call_args
    assert (str(commands[0].value), kwargs["force"]) == (command, True)


@pytest.mark.parametrize("states", [[], [AcState()]])
def test_cmd_endpoint_refuses_half_req(flask_client, states, web_ctx):
    _reported(web_ctx, *states)
    assert "error" in flask_client.post("/command", json={"device": DEVICE_ID, "mode": "cool"}).get_json()


def test_cmd_endpoint_errors_without_dev(flask_client, web_ctx):
    _reported(web_ctx, AcState("on", "dry", "low", 22.0))
    assert flask_client.post("/command", json={"mode": "off"}).get_json() == {"error": "no device"}


def test_state_prints_as_cmd():
    assert str(AcState("on", "cool", "low", 77, current_temperature=70)) == "cool:low:77"
    assert str(AcState(power="off", mode="cool")) == "off"
    assert str(AcState(power="on")) == "on"


@pytest.fixture
def mqtt_adapter():
    adapter = Thinq({"clip-1": "Living AC", "clip-2": "Bedroom AC"}, _ignore_frame)
    adapter.sent = []
    adapter.attach(adapter.sent.append)
    return adapter


def test_provisioning_learns_model_and_answers(mqtt_adapter):
    assert _provision(mqtt_adapter) == ()
    (reply,) = mqtt_adapter.sent
    assert (reply.topic, reply.payload["cmd"], reply.payload["data"]["provisioningType"]) == (
        "lime/devices/clip-1",
        "completeProvisioning",
        "preDeploy",
    )
    assert mqtt_adapter.devices() == ["clip-1"]
    assert mqtt_adapter.decode("clip/provisioning/devices/clip-1", {"cmd": "completeProvisioning"}) == ()
    assert len(mqtt_adapter.sent) == 1


def test_provisioning_ack_polls_unit(mqtt_adapter):
    assert mqtt_adapter.decode("clip/message/devices/clip-1", {"cmd": "completeProvisioning_ack"}) == ()
    assert [_data(r) for r in mqtt_adapter.sent] == [
        protocol.build_query(protocol.Query.CAPABILITIES),
        protocol.build_query(protocol.Query.VALUES),
    ]


def test_first_packet_updates_state_silently(mqtt_adapter):
    _provision(mqtt_adapter)
    decoded = mqtt_adapter.decode(
        "clip/message/devices/clip-1", {"cmd": "device_packet", "data": _frame({"mode": "cool", "fan_mode": "low", "temperature": 22})}
    )
    assert decoded == ()
    assert mqtt_adapter.fetch_state("clip-1") == AcState("on", "cool", "low", temperature=72)
    (state,) = mqtt_adapter.snapshot()
    assert state.device == Device("clip-1", "Living AC", "lg_ac")
    assert state.attributes["mode"] == "cool"


def test_packet_learns_model_unprovisioned(mqtt_adapter):
    doc = {"cmd": "device_packet", "kind": MODEL, "data": _frame({"mode": "cool", "fan_mode": "low", "temperature": 22})}
    assert mqtt_adapter.decode("clip/message/devices/clip-1", doc) == ()
    assert mqtt_adapter.devices() == ["clip-1"]
    assert mqtt_adapter.fetch_state("clip-1") == AcState("on", "cool", "low", temperature=72)


def test_later_packet_merges_reports_one_change(mqtt_adapter):
    _provision(mqtt_adapter)
    mqtt_adapter.decode(
        "clip/message/devices/clip-1", {"cmd": "device_packet", "data": _frame({"mode": "cool", "fan_mode": "low", "temperature": 22})}
    )
    decoded = mqtt_adapter.decode("clip/message/devices/clip-1", {"cmd": "device_packet", "data": _frame({"mode": "dry"})})
    assert decoded == (
        Status(
            Device("clip-1", "Living AC", "lg_ac"),
            "state",
            AcState("on", "cool", "low", temperature=72),
            AcState("on", "dry", "low", temperature=72),
            Source.EXTERNAL,
        ),
    )


@pytest.mark.parametrize(
    ("provisioned", "earlier", "frame"),
    [
        (False, [], {"mode": "cool"}),
        (True, [{"mode": "cool", "fan_mode": "low", "temperature": 22}, {"mode": "dry"}], {"mode": "dry"}),
    ],
)
def test_unchanged_packets_report_nothing(mqtt_adapter, provisioned, earlier, frame):
    if provisioned:
        _provision(mqtt_adapter)
    for values in earlier:
        _report(mqtt_adapter, **values)
    assert _report(mqtt_adapter, **frame) == ()


def test_timesync_answered(mqtt_adapter):
    assert mqtt_adapter.decode("clip/message/devices/clip-1", {"cmd": "req_timesync"}) == ()
    (reply,) = mqtt_adapter.sent
    assert (reply.topic, reply.payload["cmd"]) == ("lime/devices/clip-1", "resp_timesync")


def test_start_nudges_each_unit(mqtt_adapter):
    mqtt_adapter.start()
    assert [(msg.topic, msg.retain, _data(msg)) for msg in mqtt_adapter.sent] == [
        ("lime/devices/clip-1", True, protocol.build_query(protocol.Query.VALUES)),
        ("lime/devices/clip-2", True, protocol.build_query(protocol.Query.VALUES)),
    ]


def test_unattached_adapter_runs():
    adapter = Thinq({"clip-1": "Living AC"}, _ignore_frame)
    adapter.start()
    adapter.decode("clip/message/devices/clip-1", {"cmd": "req_timesync"})


def test_tap_sees_each_msg():
    seen = []
    adapter = Thinq({}, lambda topic, doc: seen.append((topic, doc)))
    adapter.decode("clip/message/devices/x", {"cmd": "req_timesync"})
    assert seen == [("clip/message/devices/x", {"cmd": "req_timesync"})]


@pytest.mark.parametrize(
    ("held", "command", "sent"),
    [
        (None, AcState(power=OFF), {"mode": "off"}),
        (None, AcState(ON, AcMode.COOL, "low", temperature=72), {"mode": "cool", "fan_mode": "low", "temperature": 22.2}),
        (
            {"mode": "cool", "fan_mode": "low", "temperature": 25, "power": "on"},
            AcState(ON, AcMode.COOL, "low", temperature=75),
            {"mode": "cool", "fan_mode": "low", "temperature": 23.9},
        ),
        ({"power": "off"}, AcState(power=OFF), None),
        ({"mode": "dry", "power": "on"}, AcState(ON, "dry"), None),
        ({"mode": "cool", "fan_mode": "low", "temperature": 25, "power": "on"}, AcState(ON, AcMode.COOL, "low", temperature=77), None),
    ],
)
def test_encode_sends_only_unheld_values(mqtt_adapter, held, command, sent):
    _provision(mqtt_adapter)
    if held:
        _report(mqtt_adapter, **held)
    messages = mqtt_adapter.encode(UNIT, command)
    if sent is None:
        assert messages == ()
    else:
        (msg,) = messages
        assert (msg.topic, _data(msg)) == ("lime/devices/clip-1", protocol.build_command(FM, sent))


@pytest.mark.parametrize(("report", "source"), [({"fan_mode": "high"}, Source.ORC), ({"mode": "dry"}, Source.EXTERNAL)])
def test_report_orc_only_if_shows_asked(mqtt_adapter, report, source):
    _asked_for_high_fan(mqtt_adapter)
    (status,) = _report(mqtt_adapter, **report)
    assert status.source is source


def test_answered_cmd_forgotten(mqtt_adapter):
    _asked_for_high_fan(mqtt_adapter)
    _report(mqtt_adapter, fan_mode="high")
    (status,) = _report(mqtt_adapter, fan_mode="mid")
    assert status.source is Source.EXTERNAL


def test_encode_stale_id_commands_nothing(mqtt_adapter):
    _provision(mqtt_adapter)
    assert mqtt_adapter.encode(SimpleNamespace(value="clip-stale", name="X"), AcState(power=OFF)) == ()


def test_encode_without_fieldmap_fails(mqtt_adapter):
    mqtt_adapter.decode("clip/provisioning/devices/clip-1", {"cmd": "preDeploy", "kind": "UNKNOWN"})
    with pytest.raises(RuntimeError):
        mqtt_adapter.encode(UNIT, AcState(power=OFF))


def test_ac_status_rows_decode_per_dev():
    unit = SimpleNamespace(value="clip-1", name="LIVING_ROOM_AC", label="Living Room AC")
    stub.set_state(unit, AcState("on", "cool", "low", 72, current_temperature=77))
    ctx = _ctx_with_acs(unit)
    assert api.ac_status(stub.Thinq({}, _ignore_frame), ctx) == [
        DeviceStatus(
            name="LIVING_ROOM_AC",
            label="Living Room AC",
            details={"connected": True, "power": "on", "mode": "cool", "fan": "low", "target": 72, "current": 77},
        )
    ]


def test_ac_status_disconnected_dev_blank():
    ctx = _ctx_with_acs(SimpleNamespace(value="clip-1", name="LIVING_ROOM_AC", label=None))
    assert api.ac_status(stub.Thinq({}, _ignore_frame), ctx) == [
        DeviceStatus(
            name="LIVING_ROOM_AC",
            label=None,
            details={"connected": False, "power": None, "mode": None, "fan": None, "target": None, "current": None},
        )
    ]


@pytest.fixture
def ac_statuses():
    statuses = []
    orc_api.add_listener(statuses.append)
    hub.register(stub.Thinq({AC.BEDROOM.value: "Bedroom"}, _ignore_frame))
    hub.start(inbound.on_message)
    return statuses


def test_stub_ac_keeps_settings_left_unsaid(ac_statuses):
    stub.set_state(AC.BEDROOM, AcState(power=ON, mode="cool", temperature=75))
    stub.set_state(AC.BEDROOM, AcState(power=OFF))
    assert [status.new for status in ac_statuses] == [
        AcState(power=ON, mode="cool", temperature=75),
        AcState(power=OFF, mode="cool", temperature=75),
    ]


def test_stub_ac_says_who_changed_it(ac_statuses):
    hub.command(AC.BEDROOM, AcState(power=ON))
    stub.set_state(AC.BEDROOM, AcState(power=OFF))
    assert [status.source for status in ac_statuses] == [Source.ORC, Source.EXTERNAL]


def test_stub_ac_already_as_asked_says_nothing(ac_statuses):
    stub.set_state(AC.BEDROOM, AcState(power=OFF))
    assert ac_statuses == []


def test_capture_endpoint_dumps_recorded_frames(flask_client, web_ctx):
    lg_ac.api.record_frame(web_ctx, "clip/topic", {"cmd": "device_packet", "data": "0102"})
    frames = flask_client.get("/capture").get_json()
    assert frames[-1]["topic"] == "clip/topic"
    assert frames[-1]["payload"] == {"cmd": "device_packet", "data": "0102"}


def _ctx_with_acs(*units):
    settings = m.Settings(hostname="common.lgthinq.com", fqdn="orc.local", https_advertise=443, mqtts_advertise=8883)
    return SimpleNamespace(
        plugin_state=LockedDict({lg_ac: lg_ac.State(settings)}),
        api=MagicMock(),
        log=MagicMock(),
        config=SimpleNamespace(devices=SimpleNamespace(AC=units)),
    )


def _reported(web_ctx, *states):
    hall = DeviceState(Device("hall", "Hall", "hubitat"), {"switch": "on"}, None)
    units = [DeviceState(Device(DEVICE_ID, UNIT.name, "lg_ac"), asdict(state), None) for state in states]
    web_ctx.api.device_states.return_value = [*units, hall]


def _ignore_frame(topic, doc): ...


def _frame(values):
    tlv = protocol.encode_command(FM, values)
    return (bytes([1, 1, 4, 0, 0, 0, 0x87, 2, 1, 0, len(tlv)]) + tlv + b"\x00\x00").hex()


def _data(message):
    return bytes.fromhex(message.payload["data"])


def _provision(mqtt_adapter, device_id="clip-1"):
    return mqtt_adapter.decode(f"clip/provisioning/devices/{device_id}", {"cmd": "preDeploy", "kind": MODEL})


def _report(mqtt_adapter, **values):
    return mqtt_adapter.decode("clip/message/devices/clip-1", {"cmd": "device_packet", "data": _frame(values)})


def _asked_for_high_fan(mqtt_adapter):
    _provision(mqtt_adapter)
    _report(mqtt_adapter, mode="cool", fan_mode="low", temperature=22, power="on")
    mqtt_adapter.encode(UNIT, AcState(ON, AcMode.COOL, "high", temperature=72))
