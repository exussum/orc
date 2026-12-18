from datetime import UTC, datetime

NOON = datetime(2024, 1, 1, 17, tzinfo=UTC)


def test_button_press_runs_off_network_thread(house):
    house.at(NOON)
    house.report("REMOTE", "pushed", 1)
    assert house.commands() == []

    house.drain_job_queue()
    assert house.commands() == [("LAMP", "on"), ("DEN", "on")]
