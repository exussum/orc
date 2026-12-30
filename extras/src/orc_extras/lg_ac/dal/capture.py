import json
import time
from collections.abc import MutableMapping
from typing import Any

_MAX = 1000


class Capture:
    def __init__(self, frames: MutableMapping[int, str]) -> None:
        self._frames = frames

    def record(self, topic: str, doc: dict[str, Any]) -> None:
        self._frames[time.time_ns()] = json.dumps({"ts": time.time(), "topic": topic, "payload": doc})
        for oldest in list(self._frames)[:-_MAX]:
            del self._frames[oldest]

    def dump(self) -> list[dict[str, object]]:
        return [json.loads(frame) for frame in self._frames.values()]
