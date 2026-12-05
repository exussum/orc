from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import pytest
import time_machine
from orc_extras.gmail_sorter import api, imap, sqlite
from orc_extras.gmail_sorter.api import Classify, Rule


class Login(NamedTuple):
    address: str
    password: str


ACCOUNT = Login("me@gmail-sorter.test", "placeholder")


LABELS = ["Application", "Interview", "Interviewing", "Interviewing/Recruiter", "Recruiter", "Work", "Rejection", "Ameriprise"]


NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
ALL = [Classify("spence", label) for label in LABELS]


def msg(
    msgid: str,
    subject: str,
    excerpt: str,
    labels: set[str],
    sender: str = "a@gmail-sorter.test",
    sent: datetime = datetime(2026, 12, 1, 10, tzinfo=UTC),
) -> imap.InboxMessage:
    return imap.InboxMessage(msgid, sent, sender, subject, excerpt, labels)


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
    sqlite.init_db()
    return state


@time_machine.travel(NOW, tick=False)
def test_guess_is_labelled_and_stays_in_inbox(calls: Calls) -> None:
    calls.inbox = [msg("1", "quarterly report", "quarterly report numbers", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT, classify=ALL, archive_after=WEEK)

    assert calls.applied == [("1", ("Work",), ())]
    assert sqlite.fetch_labelled(ACCOUNT.address) == {"1": sqlite.Labelled("Work", NOW, False)}


def test_low_confidence_mail_stays_put(calls: Calls) -> None:
    calls.inbox = [msg("2", "zzz", "qqq", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT, classify=ALL)

    assert calls.applied == []


def test_mail_you_labelled_is_untouched(calls: Calls) -> None:
    calls.inbox = [msg("3", "quarterly report", "quarterly report numbers", {"\\Inbox", "Recruiter"})]

    api.sort_inbox(ACCOUNT, classify=ALL)

    assert calls.applied == []


def test_sorting_never_marks_mail_read(calls: Calls) -> None:
    calls.inbox = [msg("7", "quarterly report", "quarterly report numbers", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT, classify=ALL)

    assert calls.applied
    assert calls.seen == [False] * len(calls.applied)


def test_rule_beats_the_guess(calls: Calls) -> None:
    calls.inbox = [msg("4", "quarterly report", "quarterly report numbers", {"\\Inbox"}, sender="Jobs <jobs@linkedin.com>")]

    api.sort_inbox(ACCOUNT, [Rule("spence", "*@linkedin.com", "LinkedIn")], ALL)

    assert calls.applied == [("4", ("LinkedIn",), ())]


def test_first_matching_rule_wins(calls: Calls) -> None:
    calls.inbox = [msg("5", "hi", "hi", {"\\Inbox"}, sender="felix@felix.test")]
    rules = [Rule("spence", "felix@*", "Felix"), Rule("spence", "*@felix.test", "Co-op")]

    api.sort_inbox(ACCOUNT, rules, ALL)

    assert calls.applied == [("5", ("Felix",), ())]


def test_label_kept_past_wait_is_archived(calls: Calls) -> None:
    sqlite.insert_labelled(ACCOUNT.address, "6", "Work", NOW - WEEK)
    calls.inbox = [msg("6", "x", "y", {"\\Inbox", "Work"})]

    with time_machine.travel(NOW, tick=False):
        api.sort_inbox(ACCOUNT, classify=ALL, archive_after=WEEK)

    assert calls.applied == [("6", (), ("\\Inbox",))]
    assert sqlite.fetch_labelled(ACCOUNT.address) == {}


def test_label_inside_wait_stays_in_inbox(calls: Calls) -> None:
    sqlite.insert_labelled(ACCOUNT.address, "8", "Work", NOW - timedelta(days=6))
    calls.inbox = [msg("8", "x", "y", {"\\Inbox", "Work"})]

    with time_machine.travel(NOW, tick=False):
        api.sort_inbox(ACCOUNT, classify=ALL, archive_after=WEEK)

    assert calls.applied == []


def test_removed_label_is_never_redone(calls: Calls) -> None:
    sqlite.insert_labelled(ACCOUNT.address, "9", "Work", NOW - timedelta(days=1))
    calls.inbox = [msg("9", "quarterly report", "quarterly report numbers", {"\\Inbox"})]

    with time_machine.travel(NOW, tick=False):
        api.sort_inbox(ACCOUNT, classify=ALL, archive_after=WEEK)
    with time_machine.travel(NOW + timedelta(days=30), tick=False):
        api.sort_inbox(ACCOUNT, classify=ALL, archive_after=WEEK)

    assert calls.applied == []
    assert sqlite.fetch_labelled(ACCOUNT.address)["9"].rejected


def test_changed_label_counts_as_rejected(calls: Calls) -> None:
    sqlite.insert_labelled(ACCOUNT.address, "10", "Work", NOW - WEEK)
    calls.inbox = [msg("10", "x", "y", {"\\Inbox", "Recruiter"})]

    with time_machine.travel(NOW, tick=False):
        api.sort_inbox(ACCOUNT, classify=ALL, archive_after=WEEK)

    assert calls.applied == []
    assert sqlite.fetch_labelled(ACCOUNT.address)["10"].rejected


def test_rows_leave_with_the_inbox(calls: Calls) -> None:
    sqlite.insert_labelled(ACCOUNT.address, "11", "Work", NOW)
    sqlite.reject(ACCOUNT.address, "11")

    api.sort_inbox(ACCOUNT, classify=ALL)

    assert sqlite.fetch_labelled(ACCOUNT.address) == {}


def test_pending_guesses_do_not_train(calls: Calls) -> None:
    calls.examples["Recruiter"] = [msg(f"p{i}", "quarterly report", "quarterly report numbers", {"Recruiter"}) for i in range(8)]
    for i in range(8):
        sqlite.insert_labelled(ACCOUNT.address, f"p{i}", "Recruiter", NOW)
    calls.inbox = [msg(f"p{i}", "x", "y", {"\\Inbox", "Recruiter"}) for i in range(8)]
    calls.inbox.append(msg("12", "quarterly report", "quarterly report numbers", {"\\Inbox"}))
    calls.examples["Application"] = [msg(f"a{i}", "pizza night", "pizza dinner with friends", {"Application"}) for i in range(4)]

    with time_machine.travel(NOW, tick=False):
        api.sort_inbox(ACCOUNT, classify=ALL, archive_after=WEEK)

    assert calls.applied == [("12", ("Work",), ())]


def test_guess_outside_classify_is_dropped(calls: Calls) -> None:
    calls.inbox = [msg("13", "quarterly report", "quarterly report numbers", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT, classify=[Classify("spence", "Recruiter")])

    assert calls.applied == []


def test_classified_label_guess_is_used(calls: Calls) -> None:
    calls.inbox = [msg("14", "pizza night", "pizza dinner with friends", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT, classify=[Classify("spence", "Recruiter")])

    assert calls.applied == [("14", ("Recruiter",), ())]


def test_no_classify_skips_training(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imap, "list_label", lambda channel_id, name, limit=0: pytest.fail("trained without classify"))
    calls.inbox = [msg("15", "quarterly report", "quarterly report numbers", {"\\Inbox"})]

    api.sort_inbox(ACCOUNT)

    assert calls.applied == []


def test_cycle_returns_unread_summed_across_labels(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    unread = {"Work": [msg("u1", "a", "b", {"Work"}), msg("u2", "a", "b", {"Work"})], "Recruiter": [msg("u3", "a", "b", {"Recruiter"})]}
    monkeypatch.setattr(imap, "list_unread", lambda channel_id, name: unread.get(name, []))

    assert api.cycle(ACCOUNT, [], [], timedelta()) == 3


def test_training_reads_at_most_the_cap_per_label(monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[int] = []

    def record(channel_id: int, name: str, limit: int = 0) -> list[imap.InboxMessage]:
        limits.append(limit)
        return []

    monkeypatch.setattr(imap, "user_labels", lambda channel_id: LABELS)
    monkeypatch.setattr(imap, "list_label", record)
    monkeypatch.setattr(imap, "list_inbox", lambda channel_id: [])
    sqlite.init_db()
    api.sort_inbox(ACCOUNT, classify=ALL)

    assert limits and all(limit == api.TRAINING_CAP for limit in limits)


def test_archive_rules_label_old_mail(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    found = [imap.Sender("20", "Jobs <jobs@linkedin.com>"), imap.Sender("21", "someone@else.test")]
    monkeypatch.setattr(imap, "list_archived_senders", lambda channel_id: found)

    api.label_archive(ACCOUNT, [Rule("spence", "*@linkedin.com", "LinkedIn")])

    assert calls.applied == [("20", ("LinkedIn",), ())]


def test_archive_pass_skipped_without_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imap, "list_archived_senders", lambda channel_id: pytest.fail("fetched without rules"))

    api.label_archive(ACCOUNT, [])
