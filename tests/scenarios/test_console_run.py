from tests.harness import NOON


def test_console_ad_hoc_reset_no_conflict(house):
    house.at(NOON)
    response = house.web.get("/api/run/AD_HOC_BEDROOM_ON")
    assert response.status_code == 200
    assert ("LAMP", "on") in house.commands()
    assert not [line for line in house.activity() if "conflicting" in line]
