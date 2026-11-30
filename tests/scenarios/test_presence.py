from datetime import timedelta


def test_repeat_ble_sighting_is_silent(house):
    house.ble_hears("Rex")
    house.ble_hears("Rex")

    assert house.present() == {"Rex"}
    assert house.activity() == ["Presence detected: `Rex`"]


def test_rescan_finds_ble_and_lan_people(house):
    house.rescan(ble=("Rex",), lan=("Alice",))

    assert house.present() == {"Rex", "Alice"}
    assert house.activity() == ["Presence detected: `Rex`", "Presence detected: `Alice`", "Presence rescan"]


def test_lan_scan_keeps_person_until_expiry(house):
    house.rescan(lan=("Alice",))  # hour 0
    house.advance(timedelta(hours=2))
    house.cron_scan(lan=("Alice",))  # hour 2: a sighting refreshes her
    house.advance(timedelta(hours=8))  # hour 10: 8h after the last sighting, inside the 9h window
    house.cron_scan()
    kept = house.present()
    house.advance(timedelta(hours=2))  # hour 12: 10h after the last sighting, outside it
    house.cron_scan()

    assert kept == {"Alice"}
    assert house.present() == set()
    assert house.activity() == ["Presence lost: `Alice`", "Presence rescan", "Presence detected: `Alice`"]


def test_rescan_after_expiry_keeps_person_gone(house):
    house.rescan(lan=("Alice",))
    house.advance(timedelta(hours=11))
    house.cron_scan()
    house.rescan()

    assert house.present() == set()
    assert house.activity() == ["Presence rescan", "Presence lost: `Alice`", "Presence rescan", "Presence detected: `Alice`"]


def test_expired_ble_person_is_probed_then_marked_gone(house):
    house.ble_hears("Rex")  # hour 0
    house.advance(timedelta(hours=10))
    house.cron_scan()  # Rex is not heard over BLE
    lost = house.present()
    house.ble_hears("Rex")  # Rex comes back in range; his tag is heard passively

    assert house.probed == [["Rex"]]
    assert lost == set()
    assert house.present() == {"Rex"}
    assert house.activity() == ["Presence detected: `Rex`", "Presence lost: `Rex`", "Presence detected: `Rex`"]


def test_cron_scan_skips_probe_for_heard_tag(house):
    house.ble_hears("Rex")
    house.advance(timedelta(hours=1))
    house.cron_scan()

    assert house.probed == []
    assert house.present() == {"Rex"}
    assert house.activity() == ["Presence detected: `Rex`"]
