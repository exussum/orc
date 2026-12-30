from pathlib import Path

class _Entry:
    title: str
    password: str | None

class PyKeePass:
    entries: list[_Entry]
    def __init__(self, filename: Path, password: str) -> None: ...
