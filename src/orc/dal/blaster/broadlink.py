import base64
import json

import broadlink as bl

from orc import model as m

type _Codes = dict[str, dict[str, dict[str, str]]]  # device, then "commands", then the command's name


def tv_toggle(device: m.DeviceEnum, codes_file: str) -> None:
    _send(_connect(device), _codes(codes_file)["tv"]["commands"]["toggle"])


def _connect(device: m.DeviceEnum) -> bl.Device:
    dev = bl.hello(device.value)
    for _ in range(4):
        if dev.auth():
            return dev
    raise ConnectionError(f"Broadlink auth failed for {device.value}")


def _codes(path: str) -> _Codes:
    with open(path) as f:
        codes: _Codes = json.load(f)
    return codes


def _send(dev: bl.Device, code_b64: str) -> None:
    dev.send_data(base64.b64decode(code_b64))
