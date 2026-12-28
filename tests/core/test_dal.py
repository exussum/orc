import dataclasses
import json
import threading
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec, patch

import orc_queue as oq
import pytest
import requests
import time_machine
from command_cfg import ConfigError
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from orc_engine import model as em
from orc_queue import Job, utcnow
from pychromecast.error import RequestTimeout
from pykeepass import create_database
from pywebpush import WebPushException

from orc import config, security
from orc import model as m
from orc.dal import net, push, sqlite
from orc.dal.chromecast.pychromecast import _strip_googlevideo_params
from orc.dal.findhub import nova
from orc.dal.holiday import polygon
from orc.dal.push import webpush
from orc.dal.secrets import bws, keepass
from orc.dal.weather import open_meteo
from orc.dal.weather import stub as weather_stub
from orc.model import BleKey
from tests.harness import USB, Chromecast

TRIGGER = m.Trigger("test", log_source=m.LogSource.SYSTEM)
VAPID_PRIVATE_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAE"
VAPID_PUBLIC_KEY = "BGsX0fLhLEJH-Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT-NC4v4af5uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU"
SUBSCRIPTION = m.PushSubscription("https://push.example/a", "public-key", "auth-secret")


_HOLIDAYS = [
    {"date": "2026-11-26", "exchange": "NYSE", "status": "closed"},
    {"date": "2026-11-27", "exchange": "NYSE", "status": "early-close"},
    {"date": "2026-12-25", "exchange": "NASDAQ", "status": "closed"},
]


def test_unresolvable_cast_host_reads_silent():
    import socket

    from orc.dal.chromecast import pychromecast

    with patch.object(socket, "gethostbyname", side_effect=socket.gaierror("no such host")):
        assert pychromecast.fetch_state(Chromecast.KITCHEN) == m.SoundState(what=Chromecast.KITCHEN, content=None, volume=0)


@pytest.mark.parametrize(
    "level, volume",
    [(0.009999999776482582, 1), (0.28999999165534973, 29), (1.0, 100)],
    ids=["one", "twenty_nine", "full"],
)
def test_cast_volume_rounds_level(level, volume):
    with _fake_cast(level=level):
        assert _cast_dal().fetch_state(Chromecast.KITCHEN).volume == volume


@pytest.mark.parametrize("running, queries", [(False, 0), (True, 1)], ids=["idle", "media_app_running"])
def test_cast_read_skips_idle_media_query(running, queries):
    # update_status on a cast with no media app running launches one, and the launch chimes
    with _fake_cast(media_app_running=running) as mc:
        _cast_dal().fetch_state(Chromecast.KITCHEN)
    assert mc.update_status.call_count == queries


def test_cast_play_reconnects_after_quit():
    stale = _make_cast(app_id="CC1AD845")
    fresh = _make_cast()
    with _fake_cast(casts=[stale, fresh]):
        _cast_dal().play(Chromecast.KITCHEN, m.Stream("https://example.com/a.mp3", "song"), "song")
    stale.quit_app.assert_called_once()
    stale.media_controller.play_media.assert_not_called()
    fresh.media_controller.play_media.assert_called_once()


def test_cast_play_idle_skips_quit():
    cast = _make_cast(app_id=None)
    with _fake_cast(casts=[cast]):
        _cast_dal().play(Chromecast.KITCHEN, m.Stream("https://example.com/a.mp3", "song"), "song")
    cast.quit_app.assert_not_called()


def test_cast_play_load_error_raises():
    with _fake_cast(casts=[_make_cast(player_state="IDLE", idle_reason="ERROR")]):
        with pytest.raises(RuntimeError, match="failed to load 'song'"):
            _cast_dal().play(Chromecast.KITCHEN, m.Stream("https://example.com/a.mp3", "song"), "song")


def test_cast_speak_retries_once():
    cast = _make_cast()
    _load_outcomes(cast.media_controller, ("IDLE", "ERROR"), ("PLAYING", None))
    with _fake_cast(casts=[cast]):
        _cast_dal().speak(Chromecast.KITCHEN, "hello")
    assert cast.media_controller.play_media.call_count == 2


def test_cast_speak_fails_after_two_tries():
    cast = _make_cast()
    _load_outcomes(cast.media_controller, ("IDLE", "ERROR"), ("IDLE", "ERROR"))
    with _fake_cast(casts=[cast]):
        with pytest.raises(RuntimeError, match="failed to load announcement"):
            _cast_dal().speak(Chromecast.KITCHEN, "hello")
    assert cast.media_controller.play_media.call_count == 2


@pytest.mark.parametrize(
    "state, calls",
    [("PLAYING", 1), ("BUFFERING", 1), ("PAUSED", 0), ("IDLE", 0)],
    ids=["playing", "buffering", "paused", "idle"],
)
def test_cast_pause_acts_only_when_playing(state, calls):
    cast = _make_cast(media_app_running=True, player_state=state)
    with _fake_cast(casts=[cast]):
        _cast_dal().pause(Chromecast.KITCHEN)
    assert cast.media_controller.pause.call_count == calls


@pytest.mark.parametrize(
    "state, calls",
    [("PAUSED", 1), ("PLAYING", 0)],
    ids=["paused", "playing"],
)
def test_cast_resume_acts_only_when_paused(state, calls):
    cast = _make_cast(media_app_running=True, player_state=state)
    with _fake_cast(casts=[cast]):
        _cast_dal().resume(Chromecast.KITCHEN)
    assert cast.media_controller.play.call_count == calls


def test_cast_pause_idle_never_queries():
    cast = _make_cast(media_app_running=False)
    with _fake_cast(casts=[cast]):
        _cast_dal().pause(Chromecast.KITCHEN)
    mc = cast.media_controller
    mc.update_status.assert_not_called()
    mc.pause.assert_not_called()


def test_cast_read_timeout_reads_silent():
    cast = _make_cast()
    cast.wait = Mock(side_effect=RequestTimeout("connect", 1))
    with _fake_cast(casts=[cast]):
        assert _cast_dal().fetch_state(Chromecast.KITCHEN) == m.SoundState(what=Chromecast.KITCHEN, content=None, volume=0)


def _cast_dal():
    from orc.dal.chromecast import pychromecast

    return pychromecast


def _load_outcomes(mc, *outcomes):
    """Each play_media call leaves the controller in the next (player_state, idle_reason) pair."""

    def play_media(*args, **kwargs):
        mc.status.player_state, mc.status.idle_reason = outcomes[mc.play_media.call_count - 1]

    mc.play_media.side_effect = play_media


def _make_cast(level=0.5, media_app_running=False, app_id=None, player_state="IDLE", idle_reason=None):
    from pychromecast.controllers.media import MediaController

    mc = create_autospec(MediaController, instance=True)
    mc.namespace = "urn:x-cast:com.google.cast.media"
    mc.status = SimpleNamespace(player_state=player_state, idle_reason=idle_reason)
    mc.update_status.side_effect = lambda callback_function: callback_function(True, None)
    return SimpleNamespace(
        status=SimpleNamespace(volume_level=level, app_id=app_id),
        media_controller=mc,
        quit_app=Mock(),
        socket_client=SimpleNamespace(app_namespaces=[mc.namespace] if media_app_running else []),
        wait=lambda timeout: None,
        disconnect=lambda timeout: None,
    )


@contextmanager
def _fake_cast(level=0.5, media_app_running=False, casts=None):
    """Patch connections to return `casts` in order; one cast is reused for every connection."""
    import socket

    if casts is None:
        casts = [_make_cast(level=level, media_app_running=media_app_running)]
    connect = {"return_value": casts[0]} if len(casts) == 1 else {"side_effect": casts}
    with (
        patch.object(socket, "gethostbyname", return_value="10.0.0.9"),
        patch.object(_cast_dal().pychromecast, "get_chromecast_from_host", **connect),
    ):
        yield casts[0].media_controller


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://r1---sn-abc.googlevideo.com/videoplayback?id=abc123&sig=xxx&ip=1.2.3.4",
            "https://r1---sn-abc.googlevideo.com/videoplayback?id=abc123",
        ),
        ("https://r1.googlevideo.com/videoplayback?sig=xxx&ip=1.2.3.4", "https://r1.googlevideo.com/videoplayback"),
        ("https://example.com/audio?id=abc&token=xyz", "https://example.com/audio?id=abc&token=xyz"),
        ("https://googlevideo.com.evil.example/x?id=abc&sig=xxx", "https://googlevideo.com.evil.example/x?id=abc&sig=xxx"),
        ("not a url", "not a url"),
    ],
    ids=[
        "keeps_id_drops_other_params",
        "no_id_clears_query",
        "non_googlevideo_unchanged",
        "hostname_must_end_with_googlevideo",
        "no_hostname",
    ],
)
def test_strip_googlevideo_params(url, expected):
    assert _strip_googlevideo_params(url) == expected


class TestWebPush:
    @pytest.fixture(autouse=True)
    def vapid_secret(self):
        with patch.object(config, "secrets", m.Secrets(vapid_private_key=VAPID_PRIVATE_KEY)):
            yield

    def test_public_key_from_vapid_secret(self):
        assert webpush.public_key() == VAPID_PUBLIC_KEY

    @pytest.mark.parametrize("status", [401, 403, 404, 410])
    def test_gone_response_raises_gone(self, status):
        response = SimpleNamespace(status_code=status)
        with patch("orc.dal.push.webpush.webpush", side_effect=WebPushException("gone", response=response)):
            with pytest.raises(push.Gone):
                webpush.send(SUBSCRIPTION, "Plugin", "hi", m.Notification(("leak",)))

    def test_payload_carries_link_as_given(self):
        with patch("orc.dal.push.webpush.webpush") as send:
            webpush.send(SUBSCRIPTION, "Calendar", "standup", m.Notification(("calendar",), "https://meet.google.com/abc?x=1"))
        assert json.loads(send.call_args.kwargs["data"])["url"] == "https://meet.google.com/abc?x=1"


class TestMarketHoliday:
    def _market_holiday(self, day):
        polygon._fetch_holidays.cache_clear()
        with patch("requests.get") as get:
            get.return_value.json.return_value = _HOLIDAYS
            return polygon.market_holiday(day)

    @pytest.mark.parametrize(
        ("day", "holiday"),
        [(date(2026, 11, 26), True), (date(2026, 11, 27), False), (date(2026, 12, 25), False), (date(2026, 11, 30), False)],
        ids=["nyse_closed", "early_close", "other_exchange_closed", "ordinary_day"],
    )
    def test_market_holiday(self, day, holiday):
        assert self._market_holiday(day) is holiday


class TestFindHub:
    OWNER_KEY = bytes(range(32))
    EIK = bytes(range(100, 132))
    PAIR_DATE = 1758575479

    def _devices_list(self, *devices):
        return b"".join(_field(2, _device(*d)) for d in devices)

    def test_reads_cbc_wrapped_key(self):
        iv = bytes(16)
        encryptor = Cipher(algorithms.AES(self.OWNER_KEY), modes.CBC(iv)).encryptor()  # nosemgrep: crypto-mode-without-authentication
        encrypted = iv + encryptor.update(self.EIK) + encryptor.finalize()
        reply = self._devices_list(("Galaxy S22", b"x" * 48, 1, ""), ("Chipolo POP", encrypted, self.PAIR_DATE, ""))
        assert nova.registration("Chipolo POP", reply, self.OWNER_KEY) == m.BleKey(self.EIK, self.PAIR_DATE)

    def test_reads_gcm_key_flips_mcu_tracker(self):
        nonce = bytes(12)
        encrypted = nonce + AESGCM(self.OWNER_KEY).encrypt(nonce, self.EIK, None)
        flipped = bytes(b ^ 0xFF for b in encrypted)
        reply = self._devices_list(("ESP32", flipped, self.PAIR_DATE, "003200"))
        assert nova.registration("ESP32", reply, self.OWNER_KEY) == m.BleKey(self.EIK, self.PAIR_DATE)

    def test_unknown_dev_lookup_error(self):
        with pytest.raises(LookupError, match="no Find Hub device named 'Chipolo POP'; the account has: Galaxy S22"):
            nova.registration("Chipolo POP", self._devices_list(("Galaxy S22", b"x" * 48, 1, "")), self.OWNER_KEY)

    def test_identity_key_authenticates_then_posts(self, monkeypatch):
        secrets = m.Secrets(find_hub_username="u", find_hub_aas_token="t", find_hub_android_id="a", find_hub_owner_key=self.OWNER_KEY.hex())
        monkeypatch.setattr(config, "secrets", secrets)
        iv = bytes(16)
        encryptor = Cipher(algorithms.AES(self.OWNER_KEY), modes.CBC(iv)).encryptor()  # nosemgrep: crypto-mode-without-authentication
        reply = self._devices_list(("Chipolo POP", iv + encryptor.update(self.EIK) + encryptor.finalize(), self.PAIR_DATE, ""))
        with patch.object(nova.gpsoauth, "perform_oauth", return_value={"Auth": "bearer"}) as oauth, patch("requests.post") as post:
            post.return_value.content = reply
            assert nova.identity_key("Chipolo POP") == m.BleKey(self.EIK, self.PAIR_DATE)
        assert oauth.call_args.args[:3] == ("u", "t", "a")
        assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer bearer"

    def test_refused_token_permission_error(self):
        with patch.object(nova.gpsoauth, "perform_oauth", return_value={"Error": "BadAuthentication"}):
            with pytest.raises(PermissionError, match="BadAuthentication"):
                nova.identity_key("Chipolo POP")


def _varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field(number, value):
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    return _varint(number << 3 | 2) + _varint(len(value)) + value


def _device(name, encrypted_key, pair_date, model_id):
    registration = _field(19, _field(1, encrypted_key)) + _field(23, pair_date)
    if model_id:
        registration += _field(21, model_id.encode())
    return _field(5, name.encode()) + _field(4, _field(1, registration))


def test_durations_reach_table_per_batch():
    sqlite._durations.clear()
    sqlite._pending.clear()
    for _ in range(sqlite._DURATION_BATCH - 1):
        sqlite.update_avg("x", 1.0)
    assert sqlite.durations() == {"x": (sqlite._DURATION_BATCH - 1, 1.0)}
    sqlite.load_durations()
    assert sqlite.durations() == {}
    for _ in range(sqlite._DURATION_BATCH):
        sqlite.update_avg("x", 1.0)
    sqlite.load_durations()
    assert sqlite.durations() == {"x": (sqlite._DURATION_BATCH, 1.0)}


@pytest.mark.parametrize(
    "offsets, expected",
    [([100], 100), ([100, 400], 100), ([100, 700], 700), ([100, 700, 300], 700), ([100, 700, 100], 100)],
)
def test_tag_clock_moves_past_half_window(offsets, expected):
    sqlite.upsert_tag_key("Alice", m.BleKey(bytes(32), 5))
    for offset in offsets:
        sqlite.update_tag_clock("Alice", m.TagClock(offset, 0))
    assert sqlite.fetch_tags() == [m.Tag("Alice", m.BleKey(bytes(32), 5), m.TagClock(expected, 0))]


def _noop(payload=None):
    pass


def _needs_person(person):
    pass


def _job(id, run_at, *, disable=False):
    return Job(run_at, None, _noop, id=id, name=id, disable=disable)


@pytest.fixture
def scheduler(ctx):
    return ctx.scheduler


def test_once_same_id_replaces_job(scheduler):
    soon = datetime(2030, 1, 1, 8, tzinfo=UTC)
    later = soon + timedelta(minutes=7)
    scheduler.once(_noop, soon, id="r", queue=m.Queue.ADHOC)
    scheduler.once(_noop, later, id="r", queue=m.Queue.ADHOC)
    [job] = scheduler.jobs(m.Queue.ADHOC)
    assert job.run_at == later


def test_sync_adds_missing_keeps_paused(scheduler):
    later = utcnow() + timedelta(hours=1)
    scheduler.sync([_job("a", later)], m.Queue.IOT)
    scheduler.pause_job("a", True, m.Queue.IOT)
    scheduler.sync([_job("a", later), _job("b", later)], m.Queue.IOT)
    assert {job.id: job.disable for job in scheduler.jobs(m.Queue.IOT)} == {"a": True, "b": False}


def test_sync_removes_unwanted_keeps_past_due(scheduler):
    now = utcnow()
    scheduler.sync([_job("past", now - timedelta(minutes=1)), _job("gone", now + timedelta(hours=1))], m.Queue.IOT)
    scheduler.sync([], m.Queue.IOT)
    assert [job.id for job in scheduler.jobs(m.Queue.IOT)] == ["past"]


def test_cron_rejects_a_function_orc_queue_cannot_run(scheduler):
    with pytest.raises(TypeError, match="person"):
        scheduler.cron(_needs_person, "* * * * *", id="c", name="c")


def test_sync_rejects_a_function_orc_queue_cannot_run(scheduler):
    with pytest.raises(TypeError, match="person"):
        scheduler.sync([Job(utcnow() + timedelta(hours=1), None, _needs_person, "Ann", id="a", name="a")], m.Queue.IOT)


def test_sync_updates_payload_keeps_pause(scheduler):
    later = utcnow() + timedelta(hours=1)
    scheduler.sync([Job(later, None, _noop, "old", id="a", name="a")], m.Queue.IOT)
    scheduler.pause_job("a", True, m.Queue.IOT)
    scheduler.sync([Job(later, None, _noop, "new", id="a", name="a")], m.Queue.IOT)
    [job] = scheduler.jobs(m.Queue.IOT)
    assert (job.payload, job.disable) == ("new", True)


def test_sync_skips_identical_job(scheduler):
    later = utcnow() + timedelta(hours=1)
    rule = em.Rule((), name="r", tags=frozenset({"t"}))
    scheduler.sync([Job(later, None, _noop, m.IotJob(rule, "r"), id="a", name="a")], m.Queue.IOT)
    events = []
    oq.on(scheduler.events, oq.Event.MODIFIED, lambda **kw: events.append(kw))
    scheduler.sync([Job(later, None, _noop, m.IotJob(rule, "r"), id="a", name="a")], m.Queue.IOT)
    assert events == []


@dataclasses.dataclass
class _Counted(Job):
    runs: int = 0


def test_sync_keeps_unset_fields(scheduler):
    later = utcnow() + timedelta(hours=1)
    scheduler.sync([_Counted(later, None, _noop, "old", id="a", name="a", runs=3)], m.Queue.IOT)
    scheduler.sync([Job(later, None, _noop, "new", id="a", name="a")], m.Queue.IOT)
    [job] = scheduler.jobs(m.Queue.IOT)
    assert (job.payload, job.runs) == ("new", 3)


def test_tag_clock_needs_key_row():
    sqlite.update_tag_clock("Bob", m.TagClock(100, 0))
    assert sqlite.fetch_tags() == []


def test_new_key_clears_clock_row():
    sqlite.upsert_tag_key("Alice", m.BleKey(bytes(32), 5))
    sqlite.update_tag_clock("Alice", m.TagClock(100, 0))
    sqlite.upsert_tag_key("Alice", m.BleKey(bytes([1] * 32), 5))
    assert sqlite.fetch_tags() == [m.Tag("Alice", m.BleKey(bytes([1] * 32), 5), None)]


class TestPresence:
    EIK = bytes.fromhex("0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
    NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UTC)
    ANCHOR = int(NOW.timestamp()) - 5000
    KEY = BleKey(EIK, ANCHOR)

    ADDRESS = "11:22:33:44:55:66"

    @pytest.fixture(autouse=True)
    def presence_clock(self):
        with patch.object(net.Presence, "_now", return_value=self.NOW):
            yield

    def _hear(self, frames, tags):
        presence = net.Presence()
        presence._on_heard = lambda person, when: presence.mark([person], when)
        presence._tags = tags
        presence._index = net._eid_index(tags, {}, self.NOW)
        for frame in frames:
            presence._seen(SimpleNamespace(address=self.ADDRESS), SimpleNamespace(service_data={net.FMDN_SERVICE_UUID: frame}))
        return presence

    def _present(self, presence):
        return presence.present(self.NOW - timedelta(hours=1))

    def _heard(self):
        frame = bytes([0x40]) + security.fmdn_eids(self.EIK, 5000)[1]
        return self._hear([frame], {"Alice": self.KEY})

    def test_heard_tag_names_person(self):
        presence = self._heard()
        assert self._present(presence) == {"Alice"}

    def test_neighbour_window_matches(self):
        # a slightly-off pair date lands the true window one rotation from expected
        frame = bytes([0x40]) + security.fmdn_eids(self.EIK, 5000 + security.FMDN_ROTATION_SECONDS)[0]
        presence = self._hear([frame], {"Alice": self.KEY})
        assert self._present(presence) == {"Alice"}

    def test_far_window_matches_narrows_index(self):
        far = 5000 + 6 * security.FMDN_ROTATION_SECONDS
        frame = bytes([0x40]) + security.fmdn_eids(self.EIK, far)[1]
        tags = {"Alice": self.KEY}
        presence = self._hear([frame], tags)
        assert self._present(presence) == {"Alice"}
        narrowed = net._eid_index(tags, presence._clocks.copy(), self.NOW)
        assert len(narrowed) == 9
        assert set(security.fmdn_eids(self.EIK, far)) <= narrowed.keys()

    def test_stale_clock_widens_index(self):
        tags = {"Alice": self.KEY}
        clocks = {"Alice": m.TagClock(0, int(self.NOW.timestamp()) - net._BLE_CLOCK_TRUST_SECONDS)}
        assert len(net._eid_index(tags, clocks, self.NOW)) == 3 * (2 * net._BLE_SEARCH_WINDOWS + 1)

    def test_rotation_reports_exact_clock(self):
        second = bytes([0x40]) + security.fmdn_eids(self.EIK, 5000 + security.FMDN_ROTATION_SECONDS)[1]
        presence = self._heard()
        with patch.object(sqlite, "update_tag_clock") as update:
            presence._seen(SimpleNamespace(address=self.ADDRESS), SimpleNamespace(service_data={net.FMDN_SERVICE_UUID: second}))
        update.assert_called_once_with("Alice", m.TagClock(5120 - 5000, int(self.NOW.timestamp()), second[1:]))

    def test_seeded_clock_starts_narrow(self):
        tags = {"Alice": self.KEY}
        clocks = {"Alice": m.TagClock(0, int(self.NOW.timestamp()))}
        assert len(net._eid_index(tags, clocks, self.NOW)) == 9

    def test_new_key_forgets_clock(self):
        presence = self._heard()
        presence.set_key("Alice", BleKey(bytes(32), self.ANCHOR))
        assert presence._clocks.get("Alice") is None

    def test_silence_names_nobody(self):
        presence = self._hear([], {"Alice": self.KEY})
        assert self._present(presence) == set()

    def test_wrong_key_names_nobody(self):
        frame = bytes([0x40]) + security.fmdn_eids(self.EIK, 5000)[1]
        presence = self._hear([frame], {"Alice": BleKey(bytes(32), self.ANCHOR)})
        assert self._present(presence) == set()

    def test_forget_clears_hearing(self):
        presence = self._heard()
        presence.forget(["Alice"])
        assert self._present(presence) == set()

    def test_hearing_outside_window_expires(self):
        presence = self._heard()
        assert presence.present(self.NOW + timedelta(seconds=1)) == set()

    def test_pause_hides_hearing_until_resume(self):
        presence = self._heard()
        presence.pause(self.NOW)
        assert self._present(presence) == set()
        presence.resume()
        assert self._present(presence) == {"Alice"}

    def _forgotten(self):
        with patch.object(net.Presence, "_now", return_value=self.NOW - timedelta(seconds=1)):
            presence = self._heard()
        presence.forget(["Alice"])
        return presence

    def _advertise(self, presence):
        frame = bytes([0x40]) + security.fmdn_eids(self.EIK, 5000)[1]
        presence._seen(SimpleNamespace(address=self.ADDRESS), SimpleNamespace(service_data={net.FMDN_SERVICE_UUID: frame}))

    def test_probe_marks_heard_tag(self):
        presence = self._forgotten()
        threading.Timer(0.05, self._advertise, [presence]).start()
        with patch.object(net, "_PROBE_SECONDS", 5):
            presence.probe(["Alice"])
        assert self._present(presence) == {"Alice"}

    @pytest.mark.parametrize("heard_before", [True, False], ids=["forgotten", "never_heard"])
    def test_probe_marks_nothing_if_silent(self, heard_before):
        presence = self._forgotten() if heard_before else self._hear([], {"Alice": self.KEY})
        with patch.object(net, "_PROBE_SECONDS", 0):
            presence.probe(["Alice"])
        assert self._present(presence) == set()


@pytest.mark.parametrize("scheme", ["file", "data"])
def test_bws_token_url_file_or_data(scheme, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("0.abc.def:AAAA\n")
    url = f"file://{token_file}" if scheme == "file" else "data:,0.abc.def%3AAAAA%0A"
    assert bws._get_url_value(url) == "0.abc.def:AAAA"


class TestLanTargets:
    def _resolve(self, people, addresses):
        with patch.object(net.socket, "gethostbyname", side_effect=lambda host: addresses[host]):
            return net._resolve_targets(people)

    def test_two_people_on_one_ip_both_kept(self):
        people = [
            m.Person("name1", (m.Host("phone1.local", "aa:aa"),)),
            m.Person("name2", (m.Host("phone2.local", "bb:bb"),)),
        ]
        targets, errors = self._resolve(people, {"phone1.local": "10.0.0.5", "phone2.local": "10.0.0.5"})
        assert targets == [net._Target("name1", "10.0.0.5", "aa:aa"), net._Target("name2", "10.0.0.5", "bb:bb")]
        assert errors == []

    def test_one_person_two_hosts_both_kept(self):
        person = m.Person("name1", (m.Host("phone.local", "aa:aa"), m.Host("watch.local", "cc:cc")))
        targets, _ = self._resolve([person], {"phone.local": "10.0.0.5", "watch.local": "10.0.0.6"})
        assert targets == [net._Target("name1", "10.0.0.5", "aa:aa"), net._Target("name1", "10.0.0.6", "cc:cc")]


class TestKeepass:
    @pytest.fixture(scope="session")
    @classmethod
    def keepass_db(cls, tmp_path_factory):
        path = tmp_path_factory.mktemp("keepass")
        kp = create_database(path / "secrets.kdbx", password="open sesame")
        kp.add_entry(kp.root_group, "MARKET_HOLIDAYS_URL", "", "https://m")
        kp.add_entry(kp.root_group, "FEED_URL", "", "https://x")
        # argon2 at the file's default cost is 0.19s per open; these tests only need the format
        params = kp.kdbx.header.value.dynamic_header.kdf_parameters.data.dict
        params["I"].value, params["M"].value, params["P"].value = 1, 1 << 14, 1
        kp.save()
        return str(path)

    @pytest.fixture(autouse=True)
    def config_dir(self, keepass_db):
        with patch.object(config, "config_dir", keepass_db):
            yield

    def test_typed_password_opens_db(self, keepass_db):
        with patch("orc.dal.secrets.keepass.getpass", return_value="open sesame"):
            assert keepass.fetch_secrets() == m.Secrets(market_holidays_url="https://m", other={"FEED_URL": "https://x"})

    def test_wrong_password_cfg_error(self, keepass_db):
        with patch("orc.dal.secrets.keepass.getpass", return_value="nope"):
            with pytest.raises(ConfigError):
                keepass.fetch_secrets()


def test_forecast_refetched_once_per_hour():
    open_meteo._forecast.cache_clear()
    asked = datetime(2026, 11, 26, 15, 30, tzinfo=UTC)
    payload = {"hourly": {"weather_code": [0] * 24, "temperature_2m": [50.0 + h for h in range(24)]}}
    with patch.object(open_meteo.requests, "get") as get:
        get.return_value.json.return_value = payload
        with time_machine.travel(datetime(2026, 11, 25, 9, 5, tzinfo=UTC), tick=False):
            assert open_meteo.fetch_temperature(asked, 1.0, 2.0) == 65.0
            assert open_meteo.fetch_weather(asked, 1.0, 2.0) == {m.WeatherCondition.SUNNY}
            assert get.call_count == 1
        with time_machine.travel(datetime(2026, 11, 25, 9, 55, tzinfo=UTC), tick=False):
            open_meteo.fetch_temperature(asked, 1.0, 2.0)
            assert get.call_count == 1
        with time_machine.travel(datetime(2026, 11, 25, 10, 5, tzinfo=UTC), tick=False):
            open_meteo.fetch_temperature(asked, 1.0, 2.0)
            assert get.call_count == 2
    open_meteo._forecast.cache_clear()


def test_weather_empty_on_http_error():
    open_meteo._forecast.cache_clear()
    asked = datetime(2026, 11, 26, 15, 30, tzinfo=UTC)
    with patch.object(open_meteo.requests, "get") as get:
        get.return_value.raise_for_status.side_effect = requests.HTTPError("500")
        with time_machine.travel(datetime(2026, 11, 25, 9, 5, tzinfo=UTC), tick=False):
            assert open_meteo.fetch_weather(asked, 1.0, 2.0) == frozenset()
            assert open_meteo.fetch_temperature(asked, 1.0, 2.0) is None
    open_meteo._forecast.cache_clear()


def test_stub_weather_is_what_was_set():
    asked = datetime(2026, 11, 26, 15, 30, tzinfo=UTC)
    weather_stub.set_weather(m.WeatherCondition.CLOUDY, 40.0)
    assert weather_stub.fetch_weather(asked, 1.0, 2.0) == {m.WeatherCondition.CLOUDY}
    assert weather_stub.fetch_temperature(asked, 1.0, 2.0) == 40.0
    weather_stub.set_weather(m.WeatherCondition.SUNNY, 70.0)


def test_stale_card_cache_clears_on_open_failure():
    from orc.dal.audio import pyaudio as audio

    names = ["unused", "(hw:1,0) USB", "(hw:2,0) USB"]
    pa = Mock()
    pa.get_device_count.return_value = len(names)
    pa.get_device_info_by_index.side_effect = lambda i: {"name": names[i], "maxOutputChannels": 2, "defaultSampleRate": 48000.0}
    pa.open.side_effect = [OSError("device gone"), Mock()]
    audio._find_output_device.cache_clear()
    try:
        with (
            patch.object(audio.system_volume, "card_index_for_serial", side_effect=[1, 2]) as lookup,
            patch.object(audio.pyaudio, "PyAudio", return_value=pa),
        ):
            assert audio._find_output_device(USB.DESK.value)[0] == 1
            with pytest.raises(OSError):
                audio._play_stream(USB.DESK, [b""], 1, 48000)
            assert audio._find_output_device(USB.DESK.value)[0] == 2
        assert lookup.call_count == 2
    finally:
        audio._find_output_device.cache_clear()
