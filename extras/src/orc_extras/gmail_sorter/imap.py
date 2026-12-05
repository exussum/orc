import contextlib
import email
import functools
import imaplib
import re
import ssl
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from typing import Concatenate, NamedTuple, Protocol

IMAP_HOST = "imap.gmail.com"
INBOX = "INBOX"
ALL_MAIL = '"[Gmail]/All Mail"'
SEEN_FLAG = "\\Seen"
INBOX_QUERY = '"in:inbox"'
TRAINING_LIMIT = 200
SKIPPED_LABEL_PREFIXES = ("[Gmail]", "skimmer/", "INBOX")
HEAD_BYTES = 8192
FETCH_QUERY = f"(X-GM-MSGID X-GM-LABELS BODY.PEEK[]<0.{HEAD_BYTES}>)"
FETCH_BATCH = 50
ARCHIVED_UNLABELLED_QUERY = '"has:nouserlabels -in:inbox -in:trash -in:spam"'
SENDER_QUERY = "(X-GM-MSGID BODY.PEEK[HEADER.FIELDS (FROM)])"
SENDER_BATCH = 500


type ImapItem = bytes | tuple[bytes, bytes] | None
type ImapData = list[ImapItem]
type ImapResult = tuple[str, ImapData]


class ImapConnection(Protocol):
    def select(self, mailbox: str = INBOX, readonly: bool = False) -> tuple[str, Sequence[ImapItem]]: ...

    def uid(self, command: str, *args: str) -> ImapResult: ...

    def logout(self) -> object: ...

    def list(self, directory: str = "", pattern: str = "*") -> tuple[str, Sequence[ImapItem]]: ...


class InboxMessage(NamedTuple):
    id: str
    sent: datetime
    sender: str
    subject: str
    excerpt: str
    labels: set[str]


def connect(address: str, app_password: str) -> ImapConnection:
    conn = imaplib.IMAP4_SSL(IMAP_HOST, ssl_context=ssl.create_default_context())
    conn.login(address, app_password)
    conn.select(INBOX)
    return conn


# Connections opened by the enclosing shared_connections call, one dict per thread or context.
_conns: ContextVar[dict[str, ImapConnection] | None] = ContextVar("imap_conns", default=None)


def shared_connections[**P, R](f: Callable[P, R]) -> Callable[P, R]:
    """Reuse one IMAP connection per channel for every Gmail call made inside f."""

    @functools.wraps(f)
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        if _conns.get() is not None:
            return f(*args, **kwargs)
        conns: dict[str, ImapConnection] = {}
        token = _conns.set(conns)
        try:
            return f(*args, **kwargs)
        finally:
            for conn in conns.values():
                with contextlib.suppress(imaplib.IMAP4.error, OSError):
                    conn.logout()
            _conns.reset(token)

    return call


class Credentials(Protocol):
    """A Gmail account and its app password."""

    @property
    def address(self) -> str: ...

    @property
    def password(self) -> str: ...


def remote_call[**P, R](f: Callable[Concatenate[ImapConnection, P], R]) -> Callable[Concatenate[Credentials, P], R]:
    def call(account: Credentials, /, *args: P.args, **kwargs: P.kwargs) -> R:
        conns = _conns.get()
        if conns is not None and account.address in conns:
            return f(conns[account.address], *args, **kwargs)
        conn = connect(account.address, account.password)
        if conns is None:
            return f(conn, *args, **kwargs)
        conns[account.address] = conn
        return f(conn, *args, **kwargs)

    return call


def _search_uids(data: ImapData) -> list[bytes]:
    raw = data[0]
    if not isinstance(raw, bytes):
        raise ValueError("unexpected IMAP SEARCH response")
    return raw.split()


def _label_names(raw: str) -> set[str]:
    # Gmail returns system labels with a doubled backslash, e.g. \\Inbox, which must match \Inbox.
    return {token.strip('"').replace("\\\\", "\\") for token in re.findall(r'"[^"]*"|\S+', raw)}


def _match(pattern: str, text: str) -> str:
    found = re.search(pattern, text)
    if found is None:
        raise ValueError(f"IMAP response has no match for {pattern!r}")
    return found.group(1)


UNDATED = datetime(1970, 1, 1, tzinfo=UTC)


def _sent(message: EmailMessage) -> datetime:
    try:
        sent = parsedate_to_datetime(str(message.get("Date", "")))
    except TypeError, ValueError:
        return UNDATED
    return sent if sent.tzinfo else sent.replace(tzinfo=UTC)


def _excerpt(message: EmailMessage) -> str:
    part = next((p for p in message.walk() if p.get_content_type() == "text/plain"), None)
    if part is None:
        return ""
    text = part.get_payload(decode=True)
    raw = text if isinstance(text, bytes) else b""
    return " ".join(raw.decode(part.get_content_charset() or "utf-8", errors="replace").split())


def _parse_message(head: tuple[bytes, bytes]) -> InboxMessage:
    prefix = head[0].decode()
    message = email.message_from_bytes(head[1], policy=policy.default)
    return InboxMessage(
        _match(r"X-GM-MSGID (\d+)", prefix),
        _sent(message),
        str(message.get("From", "")),
        str(message.get("Subject", "")),
        _excerpt(message),
        _label_names(_match(r"X-GM-LABELS \(([^)]*)\)", prefix)),
    )


def _fetch_all(conn: ImapConnection, uids: list[bytes]) -> list[InboxMessage]:
    messages: list[InboxMessage] = []
    for start in range(0, len(uids), FETCH_BATCH):
        batch = b",".join(uids[start : start + FETCH_BATCH]).decode()
        _, data = conn.uid("FETCH", batch, FETCH_QUERY)
        messages.extend(_parse_message(item) for item in data if isinstance(item, tuple))
    return messages


def _label_arg(label: str) -> str:
    return label if label.startswith("\\") else f'"{label}"'


_LIST_LINE = re.compile(r'\((?P<flags>[^)]*)\) "[^"]*" "?(?P<name>[^"]+)"?$')


def _user_label_names(lines: Sequence[bytes | tuple[bytes, bytes] | None]) -> list[str]:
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


@remote_call
def user_labels(conn: ImapConnection) -> list[str]:
    _, data = conn.list()
    return _user_label_names(data)


@remote_call
def list_inbox(conn: ImapConnection) -> list[InboxMessage]:
    # Labels read inside INBOX come back empty; All Mail reports them, so search and fetch there.
    conn.select(ALL_MAIL, readonly=True)
    _, data = conn.uid("SEARCH", "X-GM-RAW", INBOX_QUERY)
    return _fetch_all(conn, _search_uids(data))


@remote_call
def list_label(conn: ImapConnection, name: str, limit: int = TRAINING_LIMIT) -> list[InboxMessage]:
    conn.select(ALL_MAIL, readonly=True)
    _, data = conn.uid("SEARCH", "X-GM-RAW", f'"label:{name}"')
    return _fetch_all(conn, _search_uids(data)[-limit:])


@remote_call
def apply(
    conn: ImapConnection,
    msgid: str,
    add: tuple[str, ...] = (),
    remove: tuple[str, ...] = (),
    seen: bool = False,
) -> None:
    conn.select(ALL_MAIL)
    _, data = conn.uid("SEARCH", "X-GM-MSGID", msgid)
    uids = _search_uids(data)
    if not uids:
        return
    uid = uids[0].decode()
    if add:
        conn.uid("STORE", uid, "+X-GM-LABELS", "(" + " ".join(_label_arg(e) for e in add) + ")")
    if remove:
        conn.uid("STORE", uid, "-X-GM-LABELS", "(" + " ".join(_label_arg(e) for e in remove) + ")")
    if seen:
        conn.uid("STORE", uid, "+FLAGS", f"({SEEN_FLAG})")


class Sender(NamedTuple):
    id: str
    sender: str


@remote_call
def list_archived_senders(conn: ImapConnection) -> list[Sender]:
    conn.select(ALL_MAIL, readonly=True)
    _, data = conn.uid("SEARCH", "X-GM-RAW", ARCHIVED_UNLABELLED_QUERY)
    uids = _search_uids(data)
    senders: list[Sender] = []
    for start in range(0, len(uids), SENDER_BATCH):
        _, fetched = conn.uid("FETCH", b",".join(uids[start : start + SENDER_BATCH]).decode(), SENDER_QUERY)
        for item in fetched:
            if isinstance(item, tuple):
                head = email.message_from_bytes(item[1], policy=policy.default)
                senders.append(Sender(_match(r"X-GM-MSGID (\d+)", item[0].decode()), str(head.get("From", ""))))
    return senders


@remote_call
def list_unread(conn: ImapConnection, name: str) -> list[InboxMessage]:
    conn.select(ALL_MAIL, readonly=True)
    _, data = conn.uid("SEARCH", "X-GM-RAW", f'"label:{name} is:unread"')
    return _fetch_all(conn, _search_uids(data))
