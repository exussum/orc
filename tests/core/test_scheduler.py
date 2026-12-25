from datetime import UTC, datetime

import pytest

from orc import model as m
from orc.dal.scheduler import Scheduler, check_job


def _nothing():
    pass


def _ctx_only(*, ctx):
    pass


def _payload_and_ctx(payload, *, ctx):
    pass


def _person(person, *, ctx):
    pass


def _positional_only(value, /):
    pass


def _defaults(payload=None, *, ctx=None, extra=1):
    pass


def test_check_job_accepts_no_argument_ctx_only_and_payload_with_ctx():
    check_job(_nothing, None)
    check_job(_ctx_only, None)
    check_job(_payload_and_ctx, "x")
    check_job(_defaults, "x")


def test_check_job_names_a_required_argument_orc_queue_never_passes():
    with pytest.raises(TypeError, match="person"):
        check_job(_person, "Ann")


def test_check_job_refuses_a_required_positional_only_argument():
    with pytest.raises(TypeError, match="value"):
        check_job(_positional_only, "x")


def test_check_job_refuses_a_payload_for_a_function_that_takes_none():
    with pytest.raises(TypeError, match="takes no payload"):
        check_job(_ctx_only, "x")


def test_queueing_a_wrong_parameter_name_raises_at_the_call(tmp_path):
    scheduler = Scheduler(str(tmp_path / "jobs.sqlite"), UTC)
    with pytest.raises(TypeError, match="person"):
        scheduler.now(_person, "Ann")
    with pytest.raises(TypeError, match="takes no payload"):
        scheduler.once(_ctx_only, datetime(2030, 1, 1, tzinfo=UTC), "x")
    assert scheduler.jobs(m.Queue.ADHOC) == []
