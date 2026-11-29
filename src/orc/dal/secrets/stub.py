import base64
import datetime
import functools
import hashlib
from collections.abc import Callable
from typing import Any, override

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from orc import model as m
from orc.dal import warn_stub

REQUIRED_SECRETS: dict[str, Callable[[str], Any]] = {}

_VAPID_PRIVATE_KEY = base64.urlsafe_b64encode(hashlib.sha256(b"orc stub vapid").digest()).rstrip(b"=").decode()


def fetch_secrets() -> m.Secrets:
    warn_stub("secrets")
    return m.Secrets(
        market_holidays_url="secret_market_holidays_url",
        mqtt_user="secret_mqtt_user",
        mqtt_password="secret_mqtt_password",
        vapid_private_key=_VAPID_PRIVATE_KEY,
        find_hub_username="secret_find_hub_username",
        find_hub_aas_token="secret_find_hub_aas_token",
        find_hub_android_id="secret_find_hub_android_id",
        find_hub_owner_key="00" * 32,
        other=_StubSecrets(),
    )


class _StubSecrets(dict[str, str]):
    @override
    def __getitem__(self, key: str) -> str:
        if key.endswith("_CERT"):
            return _cert_pair(key.removesuffix("_CERT"))[0]
        elif key.endswith("_KEY"):
            return _cert_pair(key.removesuffix("_KEY"))[1]
        return f"secret_{key}"


@functools.cache
def _cert_pair(stem: str) -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"stub {stem}")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode(), key_pem.decode()
