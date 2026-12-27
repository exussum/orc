from collections.abc import Callable
from pathlib import Path
from typing import Any

from orc import model as m
from orc.dal import warn_stub
from orc.dal.chromecast import check_length

REQUIRED_SECRETS: dict[str, Callable[[str], Any]] = {}

warn_stub("chromecast")

_volumes: dict[m.DeviceEnum, int] = {}
_content: dict[m.DeviceEnum, str] = {}
_paused: set[m.DeviceEnum] = set()
_announced: list[str] = []


def fetch_state(device: m.DeviceEnum) -> m.SoundState:
    content = _content.get(device)
    playback = m.Playback.STOPPED if not content else m.Playback.PAUSED if device in _paused else m.Playback.PLAYING
    return m.SoundState(what=device, content=content, volume=_volumes.get(device, 0), playback=playback)


def download_youtube(id: str, path: Path) -> str:
    path.write_bytes(b"")
    return "Audio Stream"


def speak(device: m.DeviceEnum, text: str) -> None:
    check_length(text, "Announcement")
    _announced.append(text)
    _start_playing(device, text)


def pause(device: m.DeviceEnum) -> None:
    if device in _content:
        _paused.add(device)


def play(device: m.DeviceEnum, stream_url: m.MediaUrl, title: str) -> None:
    _start_playing(device, title)


def resume(device: m.DeviceEnum) -> None:
    _paused.discard(device)


def stop(device: m.DeviceEnum) -> None:
    _content.pop(device, None)
    _paused.discard(device)


def set_volume(device: m.DeviceEnum, lvl: int) -> None:
    _volumes[device] = lvl


def set_state(device: m.DeviceEnum, value: int | m.Playback) -> None:
    """Someone sets its volume, or starts, pauses or stops it, by hand."""
    match value:
        case m.Playback.STOPPED:
            stop(device)
        case m.Playback.PLAYING:
            _start_playing(device, "stub")
        case m.Playback.PAUSED:
            _start_playing(device, "stub")
            pause(device)
        case int():
            set_volume(device, value)


def reset() -> None:
    _volumes.clear()
    _content.clear()
    _paused.clear()
    _announced.clear()


def _start_playing(device: m.DeviceEnum, content: str) -> None:
    _content[device] = content
    _paused.discard(device)
