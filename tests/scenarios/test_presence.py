from orc_extras.sim.simulator import Log, Probe

from orc import api


def test_repeat_sighting_is_silent(house):
    house.hear_tags("Bo")
    house.wait(minutes=1)
    house.hear_tags("Bo")

    assert house.events(Log) == [Log("12:00", "system", "Presence detected: `Bo`")]
    assert api.present_names() == {"Bo"}


def test_rescan_finds_person_by_tag_or_phone(house):
    house.on_network("Cy")
    house.press_rescan("Bo")

    assert house.events(Log) == [
        Log("12:00", "manual", "Presence rescan"),
        Log("12:00", "manual", "Presence detected: `Bo`"),
        Log("12:00", "manual", "Presence detected: `Cy`"),
    ]
    assert api.present_names() == {"Bo", "Cy"}


def test_network_person_lost_at_expiry(house):
    house.on_network("Cy")
    house.press_rescan()
    house.wait(hours=2)
    house.check_presence()  # hour 2: a sighting refreshes Cy
    house.wait(hours=1)
    house.on_network()
    house.wait(hours=7)
    house.check_presence()  # hour 10: 8h after the last sighting, inside the 9h window
    house.wait(hours=2)
    house.check_presence()  # hour 12: 10h after the last sighting, outside it

    assert house.events(Log) == [
        Log("12:00", "manual", "Presence rescan"),
        Log("12:00", "manual", "Presence detected: `Cy`"),
        Log("00:00", "system", "Presence lost: `Cy`"),
    ]
    assert api.present_names() == set()


def test_rescan_after_expiry_keeps_gone(house):
    house.on_network("Cy")
    house.press_rescan()
    house.wait(hours=1)
    house.on_network()
    house.wait(hours=10)
    house.check_presence()
    house.wait(minutes=1)
    house.press_rescan()

    assert house.events(Log) == [
        Log("12:00", "manual", "Presence rescan"),
        Log("12:00", "manual", "Presence detected: `Cy`"),
        Log("22:05", "system", "Presence lost: `Cy`"),
        Log("23:01", "manual", "Presence rescan"),
    ]
    assert api.present_names() == set()


def test_expired_tag_is_probed_then_lost(house):
    house.hear_tags("Bo")
    house.wait(hours=10)
    house.check_presence()
    house.wait(minutes=1)
    house.hear_tags("Bo")

    assert house.events(Log, Probe) == [
        Log("12:00", "system", "Presence detected: `Bo`"),
        Probe("21:05", "Bo"),
        Log("21:05", "system", "Presence lost: `Bo`"),
        Log("22:01", "system", "Presence detected: `Bo`"),
    ]
    assert api.present_names() == {"Bo"}


def test_heard_tag_is_not_probed(house):
    house.hear_tags("Bo")
    house.wait(hours=1)
    house.check_presence()

    assert house.events(Log, Probe) == [Log("12:00", "system", "Presence detected: `Bo`")]
    assert api.present_names() == {"Bo"}
