import contextlib
import email
import imaplib
import re
import ssl
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from email import policy
from email.message import EmailMessage
from typing import NamedTuple, Protocol

IMAP_HOST = "imap.gmail.com"
INBOX_LABEL = "\\Inbox"
ALL_MAIL = '"[Gmail]/All Mail"'
SEEN_FLAG = "\\Seen"
INBOX_QUERY = '"in:inbox"'
SKIPPED_LABEL_PREFIXES = ("[Gmail]", "skimmer/", "INBOX")
HEAD_BYTES = 8192
FETCH_QUERY = f"(BODY.PEEK[]<0.{HEAD_BYTES}>)"
STATE_QUERY = "(X-GM-MSGID X-GM-LABELS FLAGS INTERNALDATE)"
FETCH_BATCH = 50
ARCHIVED_UNLABELLED_QUERY = '"has:nouserlabels -in:inbox -in:trash -in:spam"'
SENDER_QUERY = "(BODY.PEEK[HEADER.FIELDS (FROM)])"
BATCH = 500
# A whole FETCH response line; a literal's closing `)` arrives as its own item and doesn't match.
_RESPONSE = re.compile(rb"\d+ \(")


type ImapItem = bytes | tuple[bytes, bytes] | None
type ImapData = list[ImapItem]
type ImapResult = tuple[str, ImapData]


class ImapConnection(Protocol):
    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, Sequence[ImapItem]]: ...

    def uid(self, command: str, *args: str) -> ImapResult: ...

    def logout(self) -> object: ...

    def list(self, directory: str = "", pattern: str = "*") -> tuple[str, Sequence[ImapItem]]: ...


class InboxMessage(NamedTuple):
    """`uid` addresses the message within one session; `id` (X-GM-MSGID) is stable across sessions."""

    uid: str
    id: str
    received: datetime
    labels: frozenset[str]
    unread: bool


class Head(NamedTuple):
    sender: str
    subject: str
    excerpt: str


@contextmanager
def session(address: str, password: str, timeout: int) -> Iterator[Mailbox]:
    conn = imaplib.IMAP4_SSL(IMAP_HOST, ssl_context=ssl.create_default_context(), timeout=timeout)
    try:
        conn.login(address, password)
        conn.select(ALL_MAIL)
        yield Mailbox(conn)
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            conn.logout()


def _label_names(raw: str) -> frozenset[str]:
    # Gmail returns system labels with a doubled backslash, e.g. \\Inbox, which must match \Inbox.
    return frozenset(token.strip('"').replace("\\\\", "\\") for token in re.findall(r'"[^"]*"|\S+', raw))


def _match(pattern: str, text: str) -> str:
    found = re.search(pattern, text)
    if found is None:
        raise ValueError(f"IMAP response has no match for {pattern!r}")
    return found.group(1)


def _uid(prefix: str) -> str:
    return _match(r"\bUID (\d+)", prefix)


def _excerpt(message: EmailMessage) -> str:
    part = next((p for p in message.walk() if p.get_content_type() == "text/plain"), None)
    if part is None:
        return ""
    text = part.get_payload(decode=True)
    raw = text if isinstance(text, bytes) else b""
    return " ".join(raw.decode(part.get_content_charset() or "utf-8", errors="replace").split())


def _inbox_message(prefix: str) -> InboxMessage:
    return InboxMessage(
        _uid(prefix),
        _match(r"X-GM-MSGID (\d+)", prefix),
        datetime.strptime(_match(r'INTERNALDATE "([^"]+)"', prefix), "%d-%b-%Y %H:%M:%S %z"),
        _label_names(_match(r"X-GM-LABELS \(([^)]*)\)", prefix)),
        SEEN_FLAG not in _match(r"FLAGS \(([^)]*)\)", prefix).split(),
    )


def _head(body: bytes) -> Head:
    message = email.message_from_bytes(body, policy=policy.default)
    return Head(str(message.get("From", "")), str(message.get("Subject", "")), _excerpt(message))


def _label_arg(label: str) -> str:
    return label if label.startswith("\\") else _quote(label)


def _quote(label: str) -> str:
    escaped = label.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


_LIST_LINE = re.compile(r'\((?P<flags>[^)]*)\) "[^"]*" "?(?P<name>[^"]+)"?$')


def _user_label_names(lines: Sequence[ImapItem]) -> list[str]:
    names: list[str] = []
    for line in lines:
        if not isinstance(line, bytes):
            continue
        found = _LIST_LINE.search(line.decode(errors="replace"))
        if found is None or "\\Noselect" in found.group("flags"):
            continue
        name = found.group("name")
        if not name.startswith(SKIPPED_LABEL_PREFIXES):
            names.append(name)
    return names


class Mailbox:
    """Every Gmail message lives in All Mail with its labels, so one read-write selection serves every call."""

    def __init__(self, conn: ImapConnection) -> None:
        self._conn = conn

    def _search(self, *criteria: str) -> list[str]:
        _, data = self._conn.uid("SEARCH", *criteria)
        raw = data[0]
        if not isinstance(raw, bytes):
            raise ValueError("unexpected IMAP SEARCH response")
        return raw.decode().split()

    def _fetch(self, uids: Sequence[str], fields: str, batch: int) -> list[tuple[str, bytes]]:
        found: list[tuple[str, bytes]] = []
        for start in range(0, len(uids), batch):
            _, data = self._conn.uid("FETCH", ",".join(uids[start : start + batch]), fields)
            for item in data:
                if isinstance(item, tuple):
                    found.append((item[0].decode(), item[1]))
                elif isinstance(item, bytes) and _RESPONSE.match(item):
                    found.append((item.decode(), b""))
        return found

    def _store(self, uids: Sequence[str], change: str, labels: str) -> None:
        for start in range(0, len(uids), BATCH):
            self._conn.uid("STORE", ",".join(uids[start : start + BATCH]), change, labels)

    def user_labels(self) -> list[str]:
        _, data = self._conn.list()
        return _user_label_names(data)

    def list_inbox(self) -> list[InboxMessage]:
        return [_inbox_message(prefix) for prefix, _ in self._fetch(self._search("X-GM-RAW", INBOX_QUERY), STATE_QUERY, BATCH)]

    def heads(self, uids: Sequence[str]) -> dict[str, Head]:
        return {_uid(prefix): _head(body) for prefix, body in self._fetch(uids, FETCH_QUERY, FETCH_BATCH)}

    def list_label(self, label: str, limit: int) -> list[str]:
        return self._search("X-GM-LABELS", _quote(label))[-limit:]

    def apply(self, uids: Sequence[str], add: Sequence[str] = (), remove: Sequence[str] = ()) -> None:
        for change, labels in (("+X-GM-LABELS", add), ("-X-GM-LABELS", remove)):
            if labels:
                self._store(uids, change, "(" + " ".join(_label_arg(label) for label in labels) + ")")

    def list_archived_senders(self, skip: Collection[str]) -> dict[str, str]:
        uids = [uid for uid in self._search("X-GM-RAW", ARCHIVED_UNLABELLED_QUERY) if uid not in skip]
        return {_uid(prefix): _head(body).sender for prefix, body in self._fetch(uids, SENDER_QUERY, BATCH)}

    def list_unread(self, label: str) -> list[str]:
        return self._search("UNSEEN", "X-GM-LABELS", _quote(label))
