from typing import Protocol

from orc.model import AcState


class Transport(Protocol):
    def fetch_state(self, device_id: str) -> AcState: ...
    def devices(self) -> list[str]: ...
