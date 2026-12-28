from functools import cache
from importlib import resources  # nosemgrep
from importlib.resources.abc import Traversable  # nosemgrep
from typing import Any

_MODEL_PATH: Traversable = resources.files("orc_data") / "en_GB-alba-medium.onnx"
_CONFIG_PATH: Traversable = resources.files("orc_data") / "en_GB-alba-medium.onnx.json"


@cache
def voice() -> Any:
    from piper import PiperVoice

    return PiperVoice.load(_MODEL_PATH, _CONFIG_PATH, use_cuda=False)  # type: ignore[arg-type]
