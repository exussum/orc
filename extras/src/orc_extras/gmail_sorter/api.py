from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from fnmatch import fnmatchcase
from typing import NamedTuple

from sklearn.feature_extraction.text import CountVectorizer, TfidfTransformer
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import Pipeline

from orc_extras.gmail_sorter import imap


class Rule(NamedTuple):
    """`rule <account> <sender> <label>`: a sender glob that files mail under a label."""

    account: str
    sender: str
    label: str

    def matches(self, sender: str) -> bool:
        return fnmatchcase(sender.casefold(), self.sender.casefold())


# The Gmail label names stay as they were in skimmer so existing mail keeps its labels.
ACK_LABEL = "skimmer/ack"
GENERAL_THRESHOLD = 0.8
ALPHA = 0.1
MIN_CLASSES = 2
TRAINING_CAP = 50


def _text(message: imap.InboxMessage) -> str:
    return f"{message.sender} {message.subject} {message.excerpt}"


def _train(account: imap.Credentials, names: Sequence[str]) -> Pipeline | None:
    docs: list[str] = []
    labels: list[str] = []
    for name in names:
        for message in imap.list_label(account, name, limit=TRAINING_CAP):
            docs.append(_text(message))
            labels.append(name)
    if len(set(labels)) < MIN_CLASSES:
        return None
    model = Pipeline(
        [
            ("vect", CountVectorizer()),
            ("tfidf", TfidfTransformer()),
            ("class", MultinomialNB(alpha=ALPHA)),
        ]
    )
    model.fit(docs, labels)
    return model


def _predict(model: Pipeline | None, messages: Sequence[imap.InboxMessage]) -> list[str | None]:
    if model is None or not messages:
        return [None] * len(messages)
    proba = model.predict_proba([_text(m) for m in messages])
    best = proba.argmax(axis=1)
    confidence = proba.max(axis=1)
    return [str(model.classes_[b]) if c >= GENERAL_THRESHOLD else None for b, c in zip(best, confidence, strict=True)]


def _kept_label(rules: Sequence[Rule], names: Sequence[str], labels: set[str]) -> str | None:
    order = list(dict.fromkeys(rule.label for rule in rules))
    held = [name for name in names if name in labels]
    return min(held, key=lambda name: (order.index(name) if name in order else len(order), -len(name)), default=None)


def _rule_label(rules: Sequence[Rule], message: imap.InboxMessage) -> str | None:
    address = parseaddr(message.sender)[1]
    return next((rule.label for rule in rules if rule.matches(address)), None)


@imap.shared_connections
def sort_inbox(account: imap.Credentials, rules: Sequence[Rule] = (), wait: timedelta = timedelta()) -> None:
    names = imap.user_labels(account)
    model = _train(account, names)
    inbox = [m for m in imap.list_inbox(account) if ACK_LABEL not in m.labels and not m.seen]
    unlabelled = [m for m in inbox if not (m.labels & set(names))]
    predicted = {m.id: _rule_label(rules, m) for m in unlabelled}
    cutoff = datetime.now(UTC) - wait
    waited = [m for m in unlabelled if predicted[m.id] is None and m.sent <= cutoff]
    predicted.update(zip((m.id for m in waited), _predict(model, waited), strict=True))

    for message in inbox:
        current = _kept_label(rules, names, message.labels)
        target = current if current is not None else predicted.get(message.id)
        wanted = [target] if target else []
        add = tuple(dict.fromkeys(name for name in wanted if name not in message.labels))
        remove = tuple(name for name in names if name in message.labels and name not in wanted)
        if target and "\\Inbox" in message.labels:
            remove = (*remove, "\\Inbox")
        if add or remove:
            imap.apply(account, message.id, add=add, remove=remove)


@imap.shared_connections
def unread_by_label(account: imap.Credentials) -> dict[str, list[imap.InboxMessage]]:
    """Unread messages for each user label, keyed by label name. Labels with none are omitted."""
    found: dict[str, list[imap.InboxMessage]] = {}
    for name in imap.user_labels(account):
        unread = imap.list_unread(account, name)
        if unread:
            found[name] = unread
    return found


def cycle(account: imap.Credentials, rules: Sequence[Rule], wait: timedelta) -> int:
    """Sort the inbox by sender rules and classifier, then return the unread count across user labels."""
    sort_inbox(account, rules, wait)
    return sum(len(messages) for messages in unread_by_label(account).values())
