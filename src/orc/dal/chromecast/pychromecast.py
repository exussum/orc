import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from typing import cast as typed

import pychromecast
import yt_dlp
from pychromecast import Chromecast
from pychromecast.controllers.media import MediaController, MediaStatus
from pychromecast.error import RequestTimeout
from yarl import URL

import orc
from orc import model as m
from orc.dal.chromecast import check_length, tts_url

if TYPE_CHECKING:
    from uuid import UUID

logging.getLogger("pychromecast.controllers").addFilter(lambda record: "no session is active" not in record.getMessage())

_YDL_OPTS: dict[str, object] = {
    "format": "worstaudio[ext=m4a]",
    "overwrites": True,
    "nopart": True,
    "quiet": True,
    "no_warnings": True,
}


_PLAYING_STATES: tuple[str, ...] = ("PLAYING", "BUFFERING", "PAUSED")


def fetch_state(device: m.DeviceEnum) -> m.SoundState:
    try:
        with _cast(device, tries=1) as cast:
            return _sound_state(device, cast)
    except RequestTimeout, OSError:
        return m.SoundState(what=device, content=None, volume=0)


def download_youtube(id: str, path: Path) -> str:
    with yt_dlp.YoutubeDL({**_YDL_OPTS, "outtmpl": str(path)}) as ydl:
        info = ydl.extract_info(id, download=True)
    return info.get("title", "Audio Stream")


def speak(device: m.DeviceEnum, text: str) -> None:
    check_length(text, "Announcement")
    with _cast(device) as cast:
        mc = cast.media_controller
        for _ in range(2):
            mc.play_media(tts_url(text), "audio/mp3", title=text)
            mc.block_until_active(timeout=5)
            if mc.status.player_state != "IDLE" or mc.status.idle_reason != "ERROR":
                return
        raise RuntimeError(f"{device.name}: Chromecast failed to load announcement {text!r}")


def pause(device: m.DeviceEnum) -> None:
    _settle(device, ("PLAYING", "BUFFERING"), lambda mc: mc.pause())


def play(device: m.DeviceEnum, stream_url: m.MediaUrl, title: str) -> None:
    with _cast(device) as cast:
        # Reset so play_media loads into a fresh receiver.
        with suppress(Exception):
            cast.media_controller.stop()
        if _receiver(cast).app_id:
            cast.quit_app()
            time.sleep(1)

    # Reconnect rather than reusing `cast`/`mc` across the quit_app transition:
    # block_until_active only reports correctly the first time it's asked on a
    # given instance (https://github.com/home-assistant-libs/pychromecast/issues/335).
    with _cast(device) as cast:
        mc = cast.media_controller
        mc.play_media(stream_url, stream_url.content_type, title=title)
        mc.block_until_active(timeout=10)
        if mc.status.player_state == "IDLE" and mc.status.idle_reason == "ERROR":
            raise RuntimeError(f"{device.name}: Chromecast failed to load {title!r}")


def resume(device: m.DeviceEnum) -> None:
    _settle(device, ("PAUSED",), lambda mc: mc.play())


def stop(device: m.DeviceEnum) -> None:
    with _cast(device) as cast:
        cast.quit_app()
        time.sleep(1)


def set_volume(device: m.DeviceEnum, lvl: int) -> None:
    with _cast(device) as cast:
        cast.set_volume(lvl / 100)


class _Receiver(Protocol):
    app_id: str | None
    volume_level: float


def _receiver(cast: Chromecast) -> _Receiver:
    return typed("_Receiver", cast.status)


def _sound_state(device: m.DeviceEnum, cast: Chromecast) -> m.SoundState:
    content = None
    playback = m.Playback.STOPPED
    ms = _media_status(cast)
    if ms and ms.player_state in _PLAYING_STATES:
        content = ms.title or (_strip_googlevideo_params(ms.content_id) if ms.content_id else None)
        playback = m.Playback.PAUSED if ms.player_state == "PAUSED" else m.Playback.PLAYING
    return m.SoundState(
        what=device,
        content=content,
        volume=round(_receiver(cast).volume_level * 100),
        playback=playback,
    )


@contextmanager
def _cast(device: m.DeviceEnum, tries: int | None = None) -> Iterator[Chromecast]:
    timeout = orc.config.settings.http_timeout
    ip = socket.gethostbyname(device.value)
    cast = pychromecast.get_chromecast_from_host((ip, 8009, typed("UUID", None), None, None), tries=tries, timeout=timeout)
    try:
        cast.wait(timeout=timeout)
        yield cast
    finally:
        cast.disconnect(timeout=2)


def _strip_googlevideo_params(url: str) -> str:
    parsed = URL(url)
    if not parsed.host or not parsed.host.endswith("googlevideo.com"):
        return url
    vid_id = parsed.query.get("id")
    return str(parsed.with_query({"id": vid_id}) if vid_id is not None else parsed.with_query(None))


def _settle(device: m.DeviceEnum, states: tuple[str, ...], act: Callable[[MediaController], None]) -> None:
    with _cast(device) as cast:
        ms = _media_status(cast)
        if ms and ms.player_state in states:
            act(cast.media_controller)


def _media_status(cast: Chromecast) -> MediaStatus | None:
    mc = cast.media_controller
    # update_status on a device with no media app running launches one, which chimes
    if mc.namespace not in cast.socket_client.app_namespaces:
        return None
    replied = threading.Event()

    def on_reply(*_: object) -> None:
        replied.set()

    mc.update_status(callback_function=on_reply)
    replied.wait(orc.config.settings.http_timeout)
    return mc.status
