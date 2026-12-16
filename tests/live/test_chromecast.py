import time

import pytest

from orc import model as m
from orc.dal.chromecast import pychromecast as cast

CHROMECAST = "OFFICE_DISPLAY"
YOUTUBE_ID = "tRyDJZIor5I"
QUIET = 1  # unattended: near silent, but not 0, which fetch_state also reports for an unreachable cast
# long enough to still be playing when the test reads the state back
ANNOUNCEMENT = "This is the orc live test, checking that an announcement plays on this display. It should finish in a few seconds."


@pytest.fixture
def device(house_config):
    device = house_config.devices.Chromecast[CHROMECAST]
    before = cast.fetch_state(device)
    if before.playback is not m.Playback.STOPPED:
        pytest.skip(f"{device.name} is in use")
    try:
        cast.set_volume(device, QUIET)
        assert cast.fetch_state(device) == m.SoundState(device, None, QUIET, m.Playback.STOPPED)
        yield device
    finally:
        cast.stop(device)
        cast.set_volume(device, before.volume)


def _wait_for(device, playback, timeout=10):
    deadline = time.monotonic() + timeout
    while (state := cast.fetch_state(device)).playback is not playback and time.monotonic() < deadline:
        time.sleep(0.5)
    return state


def test_stream_play_pause_resume_stop(device):
    stream = cast.fetch_youtube_stream(YOUTUBE_ID)
    title = stream.name
    cast.play(device, stream, title)
    assert _wait_for(device, m.Playback.PLAYING) == m.SoundState(device, title, QUIET, m.Playback.PLAYING)

    cast.pause(device)
    assert _wait_for(device, m.Playback.PAUSED) == m.SoundState(device, title, QUIET, m.Playback.PAUSED)

    cast.resume(device)
    assert _wait_for(device, m.Playback.PLAYING) == m.SoundState(device, title, QUIET, m.Playback.PLAYING)

    cast.stop(device)
    assert _wait_for(device, m.Playback.STOPPED) == m.SoundState(device, None, QUIET, m.Playback.STOPPED)


def test_idle_read_launches_no_app(device):
    # reading an idle cast must not launch the media app: the launch chimes
    before = _running_app(device)
    cast.fetch_state(device)
    time.sleep(2)
    assert _running_app(device) == before


def _running_app(device):
    with cast._cast(device) as connection:
        return connection.app_id


def test_set_volume_reads_back(device):
    cast.set_volume(device, 3)
    assert cast.fetch_state(device) == m.SoundState(device, None, 3, m.Playback.STOPPED)


def test_speak_plays_announcement(device):
    cast.speak(device, ANNOUNCEMENT)
    assert cast.fetch_state(device) == m.SoundState(device, ANNOUNCEMENT, QUIET, m.Playback.PLAYING)
