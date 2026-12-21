from tests.harness import render


def test_scheduled_routine_logs_running_row(house):
    house.run_scheduled("ROUTINE_RESET")
    assert house.log_rows() == [("routine", "Running `Reset`", [])]
    assert render(house.ctx.log.last_action) == "Running `Reset`"


def test_scheduled_skip_logs_child_line(house):
    house.run_scheduled("ROUTINE_NIGHT")
    assert house.log_rows() == [("routine", "Running `Night`", ["skipped: Ann absent"])]
    assert render(house.ctx.log.last_action) == "Running `Night`"
