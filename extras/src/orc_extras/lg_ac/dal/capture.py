import json
import time
from typing import Any

from orc_extras.lg_ac.model import Frame

MAX_FRAMES = 1000


def record(frames: tuple[Frame, ...], topic: str, doc: dict[str, Any]) -> tuple[Frame, ...]:
    return (*frames, Frame(time.time(), topic, json.dumps(doc)))[-MAX_FRAMES:]


def dump(frames: tuple[Frame, ...]) -> list[dict[str, Any]]:
    return [{**frame._asdict(), "payload": json.loads(frame.payload)} for frame in frames]
