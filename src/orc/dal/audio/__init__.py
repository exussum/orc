from importlib import resources  # nosemgrep
from importlib.resources.abc import Traversable  # nosemgrep
from pathlib import Path
from typing import TYPE_CHECKING

from orc.decorators import cached

if TYPE_CHECKING:
    from piper import PiperVoice

_MODEL_PATH: Traversable = resources.files("orc_data") / "en_GB-alba-medium.onnx"
_CONFIG_PATH: Traversable = resources.files("orc_data") / "en_GB-alba-medium.onnx.json"


@cached
def voice() -> PiperVoice:
    from piper import PiperVoice

    cls: type[PiperVoice] = PiperVoice
    return cls.load(Path(str(_MODEL_PATH)), Path(str(_CONFIG_PATH)), use_cuda=False)
