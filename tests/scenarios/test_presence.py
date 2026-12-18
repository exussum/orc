from datetime import timedelta


def test_repeat_ble_sighting_is_silent(house):
    house.ble_hears("Bo")
    house.ble_hears("Bo")

    assert house.present() == {"Bo"}
    assert house.activity() == ["Presence detected: `Bo`"]


def test_rescan_finds_ble_and_lan_people(house):
    house.rescan(ble=("Bo",), lan=("Cy",))

    assert house.present() == {"Bo", "Cy"}
    assert house.activity() == ["Presence rescan", "Presence detected: `Bo`", "Presence detected: `Cy`"]


def test_lan_scan_keeps_person_until_expiry(house):
    house.rescan(lan=("Cy",))  # hour 0
    house.advance(timedelta(hours=2))
    house.cron_scan(lan=("Cy",))  # hour 2: a sighting refreshes Cy
    house.advance(timedelta(hours=8))  # hour 10: 8h after the last sighting, inside the 9h window
    house.cron_scan()
    kept = house.present()
    house.advance(timedelta(hours=2))  # hour 12: 10h after the last sighting, outside it
    house.cron_scan()

    assert kept == {"Cy"}
    assert house.present() == set()
    assert house.activity() == ["Presence lost: `Cy`", "Presence rescan", "Presence detected: `Cy`"]


def test_rescan_after_expiry_keeps_person_gone(house):
    house.rescan(lan=("Cy",))
    house.advance(timedelta(hours=11))
    house.cron_scan()
    house.rescan()

    assert house.present() == set()
    assert house.activity() == ["Presence rescan", "Presence lost: `Cy`", "Presence rescan", "Presence detected: `Cy`"]


def test_expired_ble_person_is_probed_then_marked_gone(house):
    house.ble_hears("Bo")  # hour 0
    house.advance(timedelta(hours=10))
    house.cron_scan()  # Bo is not heard over BLE
    lost = house.present()
    house.ble_hears("Bo")  # Bo comes back in range; Bo's tag is heard passively

    assert house.probed == [["Bo"]]
    assert lost == set()
    assert house.present() == {"Bo"}
    assert house.activity() == ["Presence detected: `Bo`", "Presence lost: `Bo`", "Presence detected: `Bo`"]


def test_cron_scan_skips_probe_for_heard_tag(house):
    house.ble_hears("Bo")
    house.advance(timedelta(hours=1))
    house.cron_scan()

    assert house.probed == []
    assert house.present() == {"Bo"}
    assert house.activity() == ["Presence detected: `Bo`"]
