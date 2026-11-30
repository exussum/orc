from datetime import UTC, datetime

NOON = datetime(2024, 1, 1, 17, tzinfo=UTC)


def test_console_ad_hoc_reset_no_conflict(house):
    house.at(NOON)
    response = house.web.get("/api/run/AD_HOC_BEDROOM_ON")
    assert response.status_code == 200
    assert ("BEDROOM_LAMP", "on") in house.commands()
    assert not [line for line in house.activity() if "conflicting" in line]
