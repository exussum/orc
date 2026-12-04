from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

import pytest
from orc_extras.gmail_sorter import api, imap
from orc_extras.gmail_sorter.api import Rule


class Login(NamedTuple):
    address: str
    password: str


ACCOUNT = Login("me@gmail-sorter.test", "placeholder")


LABELS = ["Application", "Interview", "Interviewing", "Interviewing/Recruiter", "Recruiter", "Work", "Rejection", "Ameriprise"]


def msg(msgid: str, subject: str, excerpt: str, labels: set[str], sender: str = "a@gmail-sorter.test") -> imap.InboxMessage:
    return imap.InboxMessage(msgid, datetime(2026, 12, 1, 10), sender, subject, excerpt, labels)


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

    assert api.cycle(ACCOUNT, []) == 3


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


def test_child_label_is_kept_over_its_parent(calls: Calls) -> None:
    calls.inbox = [msg("6", "x", "y", {"\\Inbox", "Interviewing", "Interviewing/Recruiter"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == [("6", (), ("Interviewing", "\\Inbox"))]
