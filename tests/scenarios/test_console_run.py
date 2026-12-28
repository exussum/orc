from tests.harness.simulator import Log, Set


def test_ad_hoc_reset_has_no_conflict(house):
    house.press_routine("AD_HOC_BEDROOM_ON")

    assert house.did(Log, Set) == [Log("12:00", "manual", "Running `Bedroom On`"), Set("12:00", "LAMP", "on"), Set("12:00", "DEN", "off")]
