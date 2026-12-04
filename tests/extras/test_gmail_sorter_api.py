from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import pytest
import time_machine
from orc_extras.gmail_sorter import api, imap
from orc_extras.gmail_sorter.api import Rule


class Login(NamedTuple):
    address: str
    password: str


ACCOUNT = Login("me@gmail-sorter.test", "placeholder")


LABELS = ["Application", "Interview", "Interviewing", "Interviewing/Recruiter", "Recruiter", "Work", "Rejection", "Ameriprise"]


NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
WEEK = timedelta(days=7)


def msg(
    msgid: str,
    subject: str,
    excerpt: str,
    labels: set[str],
    sender: str = "a@gmail-sorter.test",
    sent: datetime = datetime(2026, 12, 1, 10, tzinfo=UTC),
    seen: bool = False,
) -> imap.InboxMessage:
    return imap.InboxMessage(msgid, sent, sender, subject, excerpt, labels, seen)


@dataclass
class Calls:
    inbox: list[imap.InboxMessage] = field(default_factory=list)
    examples: dict[str, list[imap.InboxMessage]] = field(default_factory=dict)
    applied: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = field(default_factory=list)
    seen: list[bool] = field(default_factory=list)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    state = Calls(
        examples={
            "Work": [msg(f"w{i}", "quarterly report", "quarterly report numbers attached", {"Work"}) for i in range(4)],
            "Recruiter": [msg(f"r{i}", "pizza night", "pizza dinner with friends", {"Recruiter"}) for i in range(4)],
        }
    )

    def list_label(channel_id: int, name: str, limit: int = 0) -> list[imap.InboxMessage]:
        return state.examples.get(name, [])[-limit:] if limit else state.examples.get(name, [])

    def apply(channel_id: int, msgid: str, add: tuple[str, ...] = (), remove: tuple[str, ...] = (), seen: bool = False) -> None:
        state.applied.append((msgid, add, remove))
        state.seen.append(seen)

    monkeypatch.setattr(imap, "user_labels", lambda channel_id: LABELS)
    monkeypatch.setattr(imap, "list_label", list_label)
    monkeypatch.setattr(imap, "list_inbox", lambda channel_id: state.inbox)
    monkeypatch.setattr(imap, "apply", apply)
    return state


def test_unlabelled_mail_gets_the_group_it_is_predicted_into(calls: Calls) -> None:
    calls.inbox = [msg("1", "quarterly report", "quarterly report numbers", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == [("1", ("Work",), ("\\Inbox",))]


def test_low_confidence_mail_stays_put(calls: Calls) -> None:
    calls.inbox = [msg("2", "zzz", "qqq", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == []


def test_a_group_label_already_on_the_message_is_kept(calls: Calls) -> None:
    calls.inbox = [msg("3", "pizza night", "pizza dinner", {"\\Inbox", "Recruiter"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == [("3", (), ("\\Inbox",))]


def test_a_message_already_in_its_group_only_leaves_the_inbox(calls: Calls) -> None:
    calls.inbox = [msg("4", "x", "y", {"\\Inbox", "Work"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == [("4", (), ("\\Inbox",))]


def test_acknowledged_mail_is_left_alone(calls: Calls) -> None:
    calls.inbox = [msg("5", "quarterly report", "quarterly report numbers", {"\\Inbox", "skimmer/ack"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == []


def test_sorting_never_marks_mail_read(calls: Calls) -> None:
    calls.inbox = [msg("7", "quarterly report", "quarterly report numbers", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied
    assert calls.seen == [False] * len(calls.applied)


def test_sent_mail_is_classified_too(calls: Calls) -> None:
    calls.inbox = [msg("8", "quarterly report", "quarterly report numbers", {"\\Inbox"}, sender="sender@gmail-sorter.test")]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == [("8", ("Work",), ("\\Inbox",))]


def test_cycle_returns_unread_summed_across_labels(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    unread = {"Work": [msg("u1", "a", "b", {"Work"}), msg("u2", "a", "b", {"Work"})], "Recruiter": [msg("u3", "a", "b", {"Recruiter"})]}
    monkeypatch.setattr(imap, "list_unread", lambda channel_id, name: unread.get(name, []))

    assert api.cycle(ACCOUNT, [], timedelta()) == 3


def test_training_reads_at_most_the_cap_per_label(monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[int] = []

    def record(channel_id: int, name: str, limit: int = 0) -> list[imap.InboxMessage]:
        limits.append(limit)
        return []

    monkeypatch.setattr(imap, "user_labels", lambda channel_id: LABELS)
    monkeypatch.setattr(imap, "list_label", record)
    monkeypatch.setattr(imap, "list_inbox", lambda channel_id: [])
    api.sort_inbox(ACCOUNT)

    assert limits and all(limit == api.TRAINING_CAP for limit in limits)


def test_a_sender_rule_overrides_the_recommended_label(calls: Calls) -> None:
    calls.inbox = [msg("4", "quarterly report", "quarterly report numbers", {"\\Inbox"}, sender="Jobs <jobs@linkedin.com>")]
    rules = [Rule("spence", "*@linkedin.com", "LinkedIn")]

    api.sort_inbox(ACCOUNT, rules)

    assert calls.applied == [("4", ("LinkedIn",), ("\\Inbox",))]


def test_a_child_label_applies_only_the_child(calls: Calls) -> None:
    calls.inbox = [msg("5", "hello", "hi there", {"\\Inbox"}, sender="jobs@linkedin.com")]
    rules = [Rule("spence", "*@linkedin.com", "Interviewing/Recruiter")]

    api.sort_inbox(ACCOUNT, rules)

    assert calls.applied == [("5", ("Interviewing/Recruiter",), ("\\Inbox",))]


def test_earlier_rule_label_beats_longer(calls: Calls) -> None:
    calls.inbox = [msg("7", "x", "y", {"\\Inbox", "Work", "Recruiter"})]
    rules = [Rule("spence", "*@work.test", "Work"), Rule("spence", "*@recruiter.test", "Recruiter")]

    api.sort_inbox(ACCOUNT, rules)

    assert calls.applied == [("7", (), ("Recruiter", "\\Inbox"))]


def test_ruled_label_beats_unruled_child(calls: Calls) -> None:
    calls.inbox = [msg("8", "x", "y", {"\\Inbox", "Work", "Interviewing/Recruiter"})]

    api.sort_inbox(ACCOUNT, [Rule("spence", "*@work.test", "Work")])

    assert calls.applied == [("8", (), ("Interviewing/Recruiter", "\\Inbox"))]


def test_child_label_is_kept_over_its_parent(calls: Calls) -> None:
    calls.inbox = [msg("6", "x", "y", {"\\Inbox", "Interviewing", "Interviewing/Recruiter"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == [("6", (), ("Interviewing", "\\Inbox"))]


def test_read_mail_is_never_moved(calls: Calls) -> None:
    calls.inbox = [
        msg("9", "quarterly report", "quarterly report numbers", {"\\Inbox"}, seen=True),
        msg("10", "hi", "hi", {"\\Inbox"}, sender="jobs@linkedin.com", seen=True),
        msg("11", "x", "y", {"\\Inbox", "Work"}, seen=True),
    ]

    api.sort_inbox(ACCOUNT, [Rule("spence", "*@linkedin.com", "LinkedIn")])

    assert calls.applied == []


@time_machine.travel(NOW, tick=False)
def test_young_unread_mail_waits(calls: Calls) -> None:
    calls.inbox = [msg("12", "quarterly report", "quarterly report numbers", {"\\Inbox"}, sent=NOW - timedelta(days=6))]

    api.sort_inbox(ACCOUNT, wait=WEEK)

    assert calls.applied == []


@time_machine.travel(NOW, tick=False)
def test_unread_mail_past_wait_is_classified(calls: Calls) -> None:
    calls.inbox = [msg("13", "quarterly report", "quarterly report numbers", {"\\Inbox"}, sent=NOW - timedelta(days=8))]

    api.sort_inbox(ACCOUNT, wait=WEEK)

    assert calls.applied == [("13", ("Work",), ("\\Inbox",))]


@time_machine.travel(NOW, tick=False)
def test_rule_files_young_mail_at_once(calls: Calls) -> None:
    calls.inbox = [msg("14", "hi", "hi", {"\\Inbox"}, sender="jobs@linkedin.com", sent=NOW - timedelta(hours=1))]

    api.sort_inbox(ACCOUNT, [Rule("spence", "*@linkedin.com", "LinkedIn")], WEEK)

    assert calls.applied == [("14", ("LinkedIn",), ("\\Inbox",))]
