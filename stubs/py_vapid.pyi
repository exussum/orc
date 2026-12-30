from typing import Self

from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey

class Vapid:
    @property
    def public_key(self) -> EllipticCurvePublicKey: ...
    @classmethod
    def from_string(cls, private_key: str) -> Self: ...
