import contextlib
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from orc_extras.gmail_sorter import api, sqlite
from orc_extras.gmail_sorter.dal import imap, stub
from orc_extras.gmail_sorter.dal.imap import Head, InboxMessage
from orc_extras.gmail_sorter.model import Classify, Rule

ADDRESS = "me@gmail-sorter.test"
LABELS = ["Application", "Interview", "Interviewing/Recruiter", "Recruiter", "Work", "Ameriprise"]
NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
CUTOFF = NOW - timedelta(days=7)
ALL = [Classify("alice", label) for label in LABELS]
LINKEDIN = Rule("alice", "*@linkedin.com", "LinkedIn")
REPORT = ("quarterly report", "quarterly report numbers")
PIZZA = ("pizza night", "pizza dinner with friends")


@dataclass
class FakeBox:
    mail: list[InboxMessage] = field(default_factory=list)
    texts: dict[str, Head] = field(default_factory=dict)
    by_label: dict[str, list[str]] = field(default_factory=dict)
    archived_mail: list[str] = field(default_factory=list)
    unread: dict[str, int] = field(default_factory=dict)
    added: dict[str, list[str]] = field(default_factory=dict)
    archived: list[str] = field(default_factory=list)
    fetched: list[str] = field(default_factory=list)

    def put(
        self,
        uid: str,
        labels: Sequence[str] = (),
        text: tuple[str, str] = ("x", "y"),
        sender: str = "a@gmail-sorter.test",
        received: datetime = NOW - HOUR,
        unread: bool = True,
    ) -> None:
        self.mail.append(InboxMessage(uid, f"id{uid}", received, frozenset({"\\Inbox", *labels}), unread))
        self.texts[uid] = Head(sender, *text)

    def example(self, label: str, uids: Sequence[str], text: tuple[str, str]) -> None:
        self.by_label.setdefault(label, []).extend(uids)
        self.texts |= {uid: Head("b@gmail-sorter.test", *text) for uid in uids}

    def user_labels(self) -> list[str]:
        return LABELS

    def list_inbox(self) -> list[InboxMessage]:
        return self.mail

    def heads(self, uids: Sequence[str]) -> dict[str, Head]:
        self.fetched.extend(uids)
        return {uid: self.texts[uid] for uid in uids if uid in self.texts}

    def list_label(self, label: str, limit: int) -> list[str]:
        return self.by_label.get(label, [])[-limit:]

    def apply(self, uids: Sequence[str], add: Sequence[str] = (), remove: Sequence[str] = ()) -> None:
        for label in add:
            self.added.setdefault(label, []).extend(uids)
        if imap.INBOX_LABEL in remove:
            self.archived.extend(uids)

    def list_archived_senders(self, skip: Collection[str]) -> dict[str, str]:
        return {uid: self.texts[uid].sender for uid in self.archived_mail if uid not in skip}

    def list_unread(self, label: str) -> list[str]:
        return [f"{label}{i}" for i in range(self.unread.get(label, 0))]


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch) -> FakeBox:
    fake = FakeBox()
    fake.example("Work", [f"w{i}" for i in range(4)], REPORT)
    fake.example("Recruiter", [f"r{i}" for i in range(4)], PIZZA)
    monkeypatch.setattr(imap, "session", lambda address, password, timeout: contextlib.nullcontext(fake))
    sqlite.init_db()
    return fake


def run(rules: Sequence[Rule] = (), classify: Sequence[Classify] = ALL, scanned: set[str] | None = None) -> int:
    return api.cycle(imap, ADDRESS, "placeholder", rules, classify, CUTOFF, set() if scanned is None else scanned, 5)


def test_stub_account_has_no_mail() -> None:
    sqlite.init_db()
    assert api.cycle(stub, ADDRESS, "placeholder", (), ALL, CUTOFF, set(), 5) == set()


def test_guess_is_labelled_and_stays_in_inbox(box: FakeBox) -> None:
    box.put("1", text=REPORT)

    run()

    assert box.added == {"Work": ["1"]}
    assert box.archived == []
    assert sqlite.fetch_labelled(ADDRESS) == {"id1": "Work"}


def test_rule_beats_guess(box: FakeBox) -> None:
    box.put("4", text=REPORT, sender="Jobs <jobs@linkedin.com>")

    run([LINKEDIN])

    assert box.added == {"LinkedIn": ["4"]}


def test_first_matching_rule_wins(box: FakeBox) -> None:
    box.put("5", sender="felix@felix.test")

    run([Rule("alice", "felix@*", "Felix"), Rule("alice", "*@felix.test", "Co-op")])

    assert box.added == {"Felix": ["5"]}


@pytest.mark.parametrize("tracked", [{"id6": "Work"}, {}], ids=["sorter", "other"])
def test_archives_past_wait(box: FakeBox, tracked: dict[str, str]) -> None:
    sqlite.store(ADDRESS, {}, tracked)
    box.put("6", labels=["Work"], received=CUTOFF)

    run()

    assert box.archived == ["6"]
    assert sqlite.fetch_labelled(ADDRESS) == {}


@pytest.mark.parametrize(("labels", "received"), [(["Work"], CUTOFF + HOUR), ([], CUTOFF)], ids=["young", "unlabelled"])
def test_untouched(box: FakeBox, labels: list[str], received: datetime) -> None:
    box.put("7", labels=labels, sender="jobs@linkedin.com", received=received)

    run([LINKEDIN])

    assert (box.added, box.archived) == ({}, [])


def test_removed_label_not_reapplied(box: FakeBox) -> None:
    sqlite.store(ADDRESS, {}, {"id9": "LinkedIn"})
    box.put("9", sender="jobs@linkedin.com")

    run([LINKEDIN])

    assert box.added == {}
    assert sqlite.fetch_labelled(ADDRESS) == {"id9": "LinkedIn"}


def test_rows_leave_with_inbox(box: FakeBox) -> None:
    sqlite.store(ADDRESS, {}, {"id11": "Work"})

    run()

    assert sqlite.fetch_labelled(ADDRESS) == {}


def test_pending_guesses_do_not_train(box: FakeBox) -> None:
    box.example("Recruiter", [f"p{i}" for i in range(8)], REPORT)
    sqlite.store(ADDRESS, {}, {f"idp{i}": "Recruiter" for i in range(8)})
    for i in range(8):
        box.put(f"p{i}", labels=["Recruiter"], text=REPORT)
    box.example("Application", [f"a{i}" for i in range(4)], PIZZA)
    box.put("12", text=REPORT)

    run()

    assert box.added == {"Work": ["12"]}


def test_read_mail_follows_rules(box: FakeBox) -> None:
    box.put("17", sender="jobs@linkedin.com", unread=False)
    box.put("18", text=REPORT, unread=False)

    run([LINKEDIN])

    assert box.added == {"LinkedIn": ["17"]}


@pytest.mark.parametrize(("text", "added"), [(PIZZA, {"Recruiter": ["14"]}), (REPORT, {})], ids=["allowed", "not_allowed"])
def test_classified_guess_applied(box: FakeBox, text: tuple[str, str], added: dict[str, list[str]]) -> None:
    box.put("14", text=text)

    run(classify=[Classify("alice", "Recruiter")])

    assert box.added == added


def test_cycle_returns_unread_ids(box: FakeBox) -> None:
    box.unread = {"Work": 2, "Recruiter": 1}

    assert run() == {"Work0", "Work1", "Recruiter0"}


def test_training_reads_capped(box: FakeBox) -> None:
    box.example("Work", [f"x{i}" for i in range(150)], REPORT)
    box.put("1", text=PIZZA)

    run()

    assert {uid for uid in box.fetched if uid.startswith(("w", "x"))} == {f"x{i}" for i in range(50, 150)}


def test_archive_rules_label_old(box: FakeBox) -> None:
    box.texts |= {"20": Head("Jobs <jobs@linkedin.com>", "", ""), "21": Head("someone@else.test", "", "")}
    box.archived_mail = ["20", "21"]
    scanned: set[str] = set()

    run([LINKEDIN], scanned=scanned)
    run([LINKEDIN], scanned=scanned)

    assert box.added == {"LinkedIn": ["20"]}
    assert scanned == {"20", "21"}
