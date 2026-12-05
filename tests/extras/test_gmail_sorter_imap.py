import base64
import email
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from typing import Any, NamedTuple

import pytest
from orc_extras.gmail_sorter import imap
from orc_extras.gmail_sorter.imap import ImapData, ImapResult


class Login(NamedTuple):
    address: str
    password: str


ACCOUNT = Login("me@gmail-sorter.test", "placeholder")

SENDER = "bank@gmail-sorter.test"
DATE = "Mon, 01 Dec 2026 10:00:00 -0500"


def plain_message(text: str, subject: str = "statement") -> bytes:
    headers = (
        f"From: {SENDER}\r\nSubject: {subject}\r\nDate: {DATE}\r\n"
        "MIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n"
        "Content-Transfer-Encoding: base64\r\n\r\n"
    )
    return headers.encode() + base64.encodebytes(text.encode())


def multipart_message(text: str) -> bytes:
    headers = (
        f"From: {SENDER}\r\nSubject: statement\r\nDate: {DATE}\r\n"
        "MIME-Version: 1.0\r\nContent-Type: multipart/alternative; boundary=BB\r\n\r\n"
        "--BB\r\nContent-Type: text/plain; charset=utf-8\r\n"
        "Content-Transfer-Encoding: base64\r\n\r\n"
    )
    html = b"--BB\r\nContent-Type: text/html\r\n\r\n<p>html only</p>\r\n--BB--\r\n"
    return headers.encode() + base64.encodebytes(text.encode()) + html


def html_only_message() -> bytes:
    return (
        f"From: {SENDER}\r\nSubject: promo\r\nDate: {DATE}\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>only html</p>\r\n"
    ).encode()


def fetch_response(uid: int, msgid: int, labels: str, body: bytes) -> ImapResult:
    prefix = f"{uid} (X-GM-MSGID {msgid} X-GM-LABELS ({labels}) UID {uid} BODY[] {{{len(body)}}}".encode()
    data: ImapData = [(prefix, body), b")"]
    return "OK", data


class FakeConn:
    def __init__(
        self,
        search_results: dict[str, bytes] | None = None,
        fetches: dict[str, ImapResult] | None = None,
    ) -> None:
        self.search_results = search_results or {}
        self.fetches = fetches or {}
        self.commands: list[tuple[str, tuple[str, ...]]] = []
        self.selected: str | None = None

    def select(self, mailbox: str = imap.INBOX, readonly: bool = False) -> ImapResult:
        self.selected = mailbox
        return "OK", [b"1"]

    def list(self, directory: str = "", pattern: str = "*") -> tuple[str, Sequence[Any]]:
        return "OK", [b'(\\HasNoChildren) "/" "Amex"']

    def logout(self) -> object:
        return "BYE", [b"logged out"]

    def uid(self, command: str, *args: str) -> ImapResult:
        self.commands.append((command, args))
        if command == "SEARCH":
            return "OK", [self.search_results.get(args[-1] or "", b"")]
        if command == "FETCH":
            items: ImapData = []
            for uid in args[0].split(","):
                items.extend(item for item in self.fetches[uid][1] if isinstance(item, tuple))
            return "OK", items
        return "OK", [None]


@pytest.fixture
def connected(monkeypatch: pytest.MonkeyPatch) -> Callable[[FakeConn], FakeConn]:
    def install(conn: FakeConn) -> FakeConn:
        monkeypatch.setattr(imap, "connect", lambda address, app_password: conn)
        return conn

    return install


def test_label_names_keeps_quoted_names_with_spaces() -> None:
    assert imap._label_names('\\Inbox "Work Stuff" Later') == {"\\Inbox", "Work Stuff", "Later"}


def test_inbox_query_covers_the_whole_inbox() -> None:
    assert imap.INBOX_QUERY == '"in:inbox"'


def test_excerpt_decodes_plain_text_part_of_multipart_mail() -> None:
    message = email.message_from_bytes(multipart_message("hello   world, café"), policy=policy.default)

    assert isinstance(message, EmailMessage)
    assert imap._excerpt(message) == "hello world, café"


def test_excerpt_is_empty_for_html_only_mail() -> None:
    message = email.message_from_bytes(html_only_message(), policy=policy.default)

    assert isinstance(message, EmailMessage)
    assert imap._excerpt(message) == ""


def test_fetch_inbox_message_reads_id_labels_and_headers() -> None:
    body = plain_message("balance statement ready")
    conn = FakeConn(fetches={"7": fetch_response(7, 1278, "\\Inbox Work", body)})

    (message,) = imap._fetch_all(conn, [b"7"])

    assert message.id == "1278"
    assert message.labels == {"\\Inbox", "Work"}
    assert message.sender == SENDER
    assert message.subject == "statement"
    assert message.excerpt == "balance statement ready"
    assert message.sent == datetime(2026, 12, 1, 10, 0, tzinfo=message.sent.tzinfo)


def test_minus_zero_date_reads_as_utc() -> None:
    body = b"From: a@gmail-sorter.test\r\nSubject: s\r\nDate: Mon, 01 Dec 2026 10:00:00 -0000\r\n\r\nhi"
    conn = FakeConn(fetches={"9": fetch_response(9, 1, "\\Inbox", body)})

    (message,) = imap._fetch_all(conn, [b"9"])

    assert message.sent == datetime(2026, 12, 1, 10, tzinfo=UTC)


def test_list_inbox_fetches_every_inbox_message(connected: Callable[[FakeConn], FakeConn]) -> None:
    body = plain_message("x")
    connected(
        FakeConn(
            search_results={imap.INBOX_QUERY: b"1 2 3 4"},
            fetches={uid: fetch_response(int(uid), 100 + int(uid), "\\Inbox", body) for uid in ("1", "2", "3", "4")},
        )
    )

    messages = imap.list_inbox(ACCOUNT)

    assert [m.id for m in messages] == ["101", "102", "103", "104"]


def test_list_label_searches_all_mail_by_label(connected: Callable[[FakeConn], FakeConn]) -> None:
    conn = connected(FakeConn(search_results={'"label:Work Stuff"': b""}))

    imap.list_label(ACCOUNT, "Work Stuff")

    assert conn.selected == imap.ALL_MAIL
    assert ("SEARCH", ("X-GM-RAW", '"label:Work Stuff"')) in conn.commands


def test_apply_adds_removes_and_marks_read(connected: Callable[[FakeConn], FakeConn]) -> None:
    conn = connected(FakeConn(search_results={"1278": b"5"}))

    imap.apply(ACCOUNT, "1278", add=("Work",), remove=("\\Inbox",), seen=True)

    stores = [args for command, args in conn.commands if command == "STORE"]
    assert stores == [
        ("5", "+X-GM-LABELS", '("Work")'),
        ("5", "-X-GM-LABELS", "(\\Inbox)"),
        ("5", "+FLAGS", "(\\Seen)"),
    ]


def test_apply_does_nothing_when_the_message_is_gone(connected: Callable[[FakeConn], FakeConn]) -> None:
    conn = connected(FakeConn(search_results={"1278": b""}))

    imap.apply(ACCOUNT, "1278", add=("Work",))

    assert not [command for command, _ in conn.commands if command == "STORE"]


def test_list_inbox_reads_labels_from_all_mail(connected: Callable[[FakeConn], FakeConn]) -> None:
    conn = connected(FakeConn(search_results={imap.INBOX_QUERY: b""}))

    imap.list_inbox(ACCOUNT)

    assert conn.selected == imap.ALL_MAIL


def test_a_message_without_a_usable_date_still_parses() -> None:
    body = b"From: a@gmail-sorter.test\r\nSubject: no date\r\n\r\nhello"
    conn = FakeConn(fetches={"8": fetch_response(8, 1, "\\Inbox", body)})

    (message,) = imap._fetch_all(conn, [b"8"])

    assert message.sent == datetime(1970, 1, 1, tzinfo=UTC)
    assert message.subject == "no date"


def test_fetch_all_sends_one_command_per_batch() -> None:
    body = plain_message("x")
    uids = [str(i) for i in range(1, 121)]
    conn = FakeConn(fetches={uid: fetch_response(int(uid), int(uid), "\\Inbox", body) for uid in uids})

    messages = imap._fetch_all(conn, [uid.encode() for uid in uids])

    assert len(messages) == 120
    assert [c for c, _ in conn.commands].count("FETCH") == 3


def test_system_labels_with_a_doubled_backslash_match_inbox() -> None:
    assert imap._label_names('\\\\Inbox "Work"') == {"\\Inbox", "Work"}


def test_shared_connections_reuse_one_connection_per_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[FakeConn] = []

    def connect(address: str, app_password: str) -> FakeConn:
        conn = FakeConn(search_results={imap.INBOX_QUERY: b""})
        opened.append(conn)
        return conn

    monkeypatch.setattr(imap, "connect", connect)

    @imap.shared_connections
    def run() -> None:
        imap.list_inbox(ACCOUNT)
        imap.list_label(ACCOUNT, "Work")

    run()
    assert len(opened) == 1

    imap.list_inbox(ACCOUNT)
    assert len(opened) == 2


def test_user_labels_skips_system_folders_and_unselectable_ones() -> None:
    lines = [
        b'(\\HasNoChildren) "/" "Amex"',
        b'(\\HasNoChildren) "/" "skimmer/ack"',
        b'(\\HasChildren \\Noselect) "/" "[Gmail]"',
        b'(\\HasNoChildren) "/" "INBOX"',
        b'(\\HasNoChildren) "/" "Work Stuff"',
    ]

    assert imap._user_label_names(lines) == ["Amex", "Work Stuff"]


def test_archived_senders_read_id_and_from(connected: Callable[[FakeConn], FakeConn]) -> None:
    head = b"From: Bank <bank@gmail-sorter.test>\r\n\r\n"
    conn = connected(
        FakeConn(
            search_results={imap.ARCHIVED_UNLABELLED_QUERY: b"3"},
            fetches={"3": ("OK", [(b"3 (X-GM-MSGID 77 BODY[HEADER.FIELDS (FROM)] {40}", head), b")"])},
        )
    )

    assert imap.list_archived_senders(ACCOUNT) == [imap.Sender("77", "Bank <bank@gmail-sorter.test>")]
    assert conn.selected == imap.ALL_MAIL
