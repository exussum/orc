import time
from collections import deque
from typing import Any

MAX_FRAMES = 1000


def record(frames: deque[dict[str, object]], topic: str, doc: dict[str, Any]) -> None:
    frames.append({"ts": time.time(), "topic": topic, "payload": doc})
