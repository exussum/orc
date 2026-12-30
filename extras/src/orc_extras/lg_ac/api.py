# Copyright (C) 2025-2026 exussum
# The ThinQ2 clip protocol was reverse-engineered by anszom in rethink, GPL-2.0:
# https://github.com/anszom/rethink. This is a Python reimplementation.
#
# This file is part of orc.
#
# orc is free software: you can redistribute it and/or modify it under the terms
# of the GNU General Public License version 3 as published by the Free Software
# Foundation.
#
# orc is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
# without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with
# orc. If not, see <https://www.gnu.org/licenses/>.

import datetime
import enum
import json
import os
from pathlib import Path
from typing import TypedDict

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from orc_engine import cast
from yarl import URL

from orc import security
from orc.model import CA, OFF, ON, AcState, Certificate
from orc.plugins import cached
from orc_extras.lg_ac import model as m

_RESULT_OK = "0000"
_VALID_FROM = datetime.datetime(2026, 6, 1, tzinfo=datetime.UTC)
_VALID_TO = datetime.datetime(2036, 6, 1, tzinfo=datetime.UTC)

#
# The field map (TLV ids, mode/fan codes, temp scaling) lives in JSON, NOT here —
# one file per device model at fieldmap/<kind>.json (kind comes from the device's
# preDeploy payload, e.g. WIN_056905_WW). load_fieldmap() reads a model's map;
# an unknown model leaves the codec inert (capture-only).
# Override the directory with LG_AC_FIELDMAP_DIR.
FIELDMAP_DIR = Path(os.environ.get("LG_AC_FIELDMAP_DIR") or Path(__file__).parent / "fieldmap")
_ON = (True, "ON", "on", 1)


class Query(enum.IntEnum):
    """TLV 0x1f5 query type sent to the device."""

    CAPABILITIES = 1
    VALUES = 2


_ca: CA | None = None


class _Temperature(TypedDict):
    min: float
    max: float
    divisor: int


class _FieldmapFile(TypedDict):
    fields: dict[str, str]
    modes: dict[str, int]
    fans: dict[str, int]
    temperature: _Temperature


@cached
def load_fieldmap(model: str) -> m.Fieldmap | None:
    path = FIELDMAP_DIR / f"{model}.json"
    if not path.exists():
        return None
    raw: _FieldmapFile = json.loads(path.read_text())
    return m.Fieldmap(
        power=int(raw["fields"]["power"], 16),
        mode=int(raw["fields"]["mode"], 16),
        fan=int(raw["fields"]["fan_mode"], 16),
        current_temp=int(raw["fields"]["current_temperature"], 16),
        target_temp=int(raw["fields"]["temperature"], 16),
        mode_to_code=raw["modes"],
        fan_to_code=raw["fans"],
        min_c=float(raw["temperature"]["min"]),
        max_c=float(raw["temperature"]["max"]),
        temp_div=raw["temperature"]["divisor"],
    )


def dissect(raw: bytes) -> m.DissectedPacket:
    fields: list[m.TLVField] = []
    offset = 0
    total = len(raw)
    while offset + 2 <= total:
        byte0 = raw[offset]
        byte1 = raw[offset + 1]
        type_id = (byte0 << 2) | (byte1 >> 6)
        length = (byte1 >> 4) & 3
        end = offset + 2 + length
        if end > total:
            break
        value = byte1 & 0x0F if length == 0 else int.from_bytes(raw[offset + 2 : end], "big")
        fields.append(m.TLVField(type_id, value, length))
        offset = end
    return m.DissectedPacket(fields=fields, remainder=raw[offset:])


def state_from_raw(fm: m.Fieldmap, raw: dict[int, int]) -> AcState:
    values: dict[str, object] = {}
    if fm.power in raw:
        values["power"] = ON if raw[fm.power] else OFF
    if fm.mode in raw:
        mode_by_code = {code: name for name, code in fm.mode_to_code.items()}
        values["mode"] = mode_by_code.get(raw[fm.mode])
    if fm.fan in raw:
        fan_by_code = {code: name for name, code in fm.fan_to_code.items()}
        values["fan_mode"] = fan_by_code.get(raw[fm.fan])
    # The wire is °C; AcState carries °F so nothing downstream handles Celsius.
    if fm.current_temp in raw:
        values["current_temperature"] = _fahrenheit(raw[fm.current_temp] / fm.temp_div)
    if fm.target_temp in raw:
        values["temperature"] = _fahrenheit(raw[fm.target_temp] / fm.temp_div)
    return AcState(**values)  # type: ignore[arg-type]


def celsius(fahrenheit: float) -> float:
    return round((fahrenheit - 32) * 5 / 9, 1)


def build_query(query: Query) -> bytes:
    # 0x1f5 selects the query type; header [1,1,2,2,1].
    return _build_frame(2, 2, 1, m.TLVField.of(0x1F5, query).encode())


def frame_tlv(payload: bytes) -> m.DissectedPacket | None:
    # A device (fromDevice) TLV frame: 04 00 00 00 {87|a7} 02 {01|04} seq len <tlv> crc.
    b = payload
    if (
        len(b) >= 13
        and b[2] == 0x04
        and b[3] == 0x00
        and b[4] == 0x00
        and b[5] == 0x00
        and b[6] in (0x87, 0xA7)
        and b[7] == 0x02
        and b[8] in (0x01, 0x04)
        and b[10] == len(b) - 13
    ):
        return dissect(b[11 : len(b) - 2])
    return None


def encode_command(fm: m.Fieldmap, values: dict[str, object]) -> bytes:
    fields: list[m.TLVField] = []
    for name, value in values.items():
        match name:
            case "power":
                fields.append(m.TLVField.of(fm.power, 1 if value in _ON else 0))
            case "mode":
                if value == "off":
                    fields.append(m.TLVField.of(fm.power, 0))
                else:
                    fields.append(m.TLVField.of(fm.power, 1))
                    fields.append(m.TLVField.of(fm.mode, fm.mode_to_code[str(value)]))
            case "fan_mode":
                fields.append(m.TLVField.of(fm.fan, fm.fan_to_code[str(value)]))
            case "temperature":
                fields.append(m.TLVField.of(fm.target_temp, _clamp_temp(fm, value)))
            case _:
                raise KeyError(f"unknown AC field: {name}")
    return m.DissectedPacket(fields=fields).rebuild()


def build_command(fm: m.Fieldmap, values: dict[str, object]) -> bytes:
    # command frame uses header [1,1,2,1,1]
    return _build_frame(2, 1, 1, encode_command(fm, values))


def route(api_host: str, https_advertise: int, mqtt_host: str, mqtts_advertise: int) -> dict[str, object]:
    return {
        "resultCode": _RESULT_OK,
        "result": {
            "apiServer": str(URL.build(scheme="https", host=api_host, port=https_advertise)),
            "mqttServer": str(URL.build(scheme="ssl", host=mqtt_host, port=mqtts_advertise)),
        },
    }


def cert_response(pem: bytes) -> dict[str, object]:
    return {"resultCode": _RESULT_OK, "result": {"certificatePem": pem.decode()}}


def deploy(device_id: str, mid: int, cmd: str = "completeProvisioning") -> dict[str, object]:
    # Echo the phase the device asked for (preDeploy, then deploy); it drives the
    # sequence itself. mid is a fresh id — the device doesn't require it to match
    # its request.
    provisioning_type = cmd
    return {
        "did": device_id,
        "mid": mid,
        "cmd": "completeProvisioning",
        "type": 0,
        "data": {
            "result": 0,
            "host": "message",
            "appInfo": {
                "host": "message",
                "publication": {
                    "message": f"clip/message/devices/{device_id}",
                    "provisioning": f"clip/provisioning/devices/{device_id}",
                },
            },
            "provisioningType": provisioning_type,
            "deployInterval": 600,
        },
    }


def configure(ca_cert_pem: bytes, ca_key_pem: bytes) -> None:
    global _ca
    _ca = security.load_ca(ca_cert_pem, ca_key_pem)


def ca() -> Certificate:
    loaded = _require_ca()
    return security.pem(loaded.cert)


def sign_device_csr(csr_pem: bytes, device_id: str) -> bytes:
    # The device's CSR is non-canonical DER that strict parsers reject. We don't
    # need to validate its self-signature (it's enrolling on our own network) —
    # extract the public key ahead of the offending field and sign a cert for it.
    spki = _csr_public_key_der(security.pem_to_der(csr_pem))
    public_key = cast.instance(serialization.load_der_public_key(spki), ec.EllipticCurvePublicKey)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device_id)])
    cert = security.sign(
        _require_ca(),
        subject,
        public_key,
        [x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH])],
        not_before=_VALID_FROM,
        not_after=_VALID_TO,
    )
    return cert.public_bytes(serialization.Encoding.PEM)


def _fahrenheit(celsius: float) -> int:
    return round(celsius * 9 / 5 + 32)


def _clamp_temp(fm: m.Fieldmap, celsius: object) -> int:
    value = max(fm.min_c, min(fm.max_c, float(celsius)))  # type: ignore[arg-type]
    return round(value * fm.temp_div)


def _crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _build_frame(b2: int, b3: int, b4: int, tlv: bytes) -> bytes:
    # AABB frame: [01 01 | 04 00 00 00 65 b2 b3 b4 len | <tlv> | crc16]
    body = bytes([0x04, 0x00, 0x00, 0x00, 0x65, b2, b3, b4, len(tlv)]) + tlv
    crc = _crc16(body)
    return bytes([0x01, 0x01]) + body + bytes([crc >> 8, crc & 0xFF])


def _require_ca() -> CA:
    if _ca is None:
        raise RuntimeError("CA not loaded; call configure(ca_cert, ca_key)")
    return _ca


def _tlv(data: bytes, i: int) -> tuple[int, int]:
    length = data[i + 1]
    if length & 0x80:
        n = length & 0x7F
        length = int.from_bytes(data[i + 2 : i + 2 + n], "big")
        start = i + 2 + n
    else:
        start = i + 2
    return start, start + length


def _children(data: bytes, start: int, end: int) -> list[tuple[int, int]]:
    spans = []
    i = start
    while i < end:
        _, elem_end = _tlv(data, i)
        spans.append((i, elem_end))
        i = elem_end
    return spans


def _csr_public_key_der(csr_der: bytes) -> bytes:
    # CertificationRequest ::= SEQUENCE { info, signatureAlgorithm, signature }
    # info ::= SEQUENCE { version, subject, subjectPublicKeyInfo, [0] attributes }
    outer_start, outer_end = _tlv(csr_der, 0)
    info_start, info_end = _children(csr_der, outer_start, outer_end)[0]
    info_val_start, _ = _tlv(csr_der, info_start)
    spki_start, spki_end = _children(csr_der, info_val_start, info_end)[2]
    return csr_der[spki_start:spki_end]
