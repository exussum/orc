from orc_engine import model as em
from orc_extras.sim.simulator import Log, Set, status

from orc import config
from orc import model as m

RESUME, MOVIE, RESTORE = 1, 2, 3  # what the config has each button on the remote run


def test_remote_button_runs_its_routine(house):
    house.do(status(config.devices.Button.REMOTE, m.ButtonEvent.PUSHED, RESUME))
    house.run_ready_jobs()

    assert house.events(Set) == [Set("12:00", "LAMP", "on"), Set("12:00", "DEN", "on")]


def test_restore_button_resumes_music_after_movie(house):
    kitchen = config.devices.Chromecast.KITCHEN
    house.do(em.Command(m.Devices(kitchen), 40))
    house.wait(minutes=1)
    house.do(em.Command(m.Devices(kitchen), m.Playback.PLAYING))
    house.wait(minutes=1)
    house.do(status(config.devices.Button.REMOTE, m.ButtonEvent.PUSHED, MOVIE))
    house.wait(minutes=90)
    house.do(status(config.devices.Button.REMOTE, m.ButtonEvent.PUSHED, RESTORE))
    house.run_ready_jobs()

    assert house.rows(Log, Set) == [
        [
            Log("12:02", "external", "Running `Movie`"),
            Log("12:02", "external", "Snapshot for `Movie` until 15:02: 💡 0 · 🔊 1"),
            Set("12:02", "LAMP", "off"),
            Set("12:02", "DEN", "off"),
            Set("12:02", "KITCHEN", "pause"),
        ],
        [
            Log("13:32", "external", "Running `Restore Snapshot`"),
            Log("13:32", "external", "Snapshot for `Movie` restored"),
            Set("13:32", "KITCHEN", 40),
            Set("13:32", "LAMP", "off"),
            Set("13:32", "DEN", "off"),
            Set("13:32", "KITCHEN", "resume"),
        ],
    ]
    assert config.providers.chromecast.fetch_state(kitchen) == m.SoundState(kitchen, "stub", 40, m.Playback.PLAYING)
