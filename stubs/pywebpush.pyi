from collections.abc import Mapping

import requests
from py_vapid import Vapid

class WebPushException(Exception):
    response: requests.Response | None

def webpush(
    subscription_info: Mapping[str, str | Mapping[str, str]],
    data: str,
    vapid_private_key: Vapid,
    vapid_claims: dict[str, str | int],
    timeout: float,
    ttl: int,
) -> requests.Response: ...
