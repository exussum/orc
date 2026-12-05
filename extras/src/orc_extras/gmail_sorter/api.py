from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from fnmatch import fnmatchcase
from typing import NamedTuple

from sklearn.feature_extraction.text import CountVectorizer, TfidfTransformer
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import Pipeline

from orc_extras.gmail_sorter import imap, sqlite


class Rule(NamedTuple):
    """`rule <account> <sender> <label>`: a sender glob that files mail under a label."""

    account: str
    sender: str
    label: str

    def matches(self, sender: str) -> bool:
        return fnmatchcase(sender.casefold(), self.sender.casefold())


class Classify(NamedTuple):
    """`classify <account> <label>`: a label the classifier may file mail under."""

    account: str
    label: str


GENERAL_THRESHOLD = 0.8
ALPHA = 0.1
MIN_CLASSES = 2
TRAINING_CAP = 100


def _text(message: imap.InboxMessage) -> str:
    return f"{message.sender} {message.subject} {message.excerpt}"


def _train(account: imap.Credentials, names: Sequence[str], pending: set[str]) -> Pipeline | None:
    docs: list[str] = []
    labels: list[str] = []
    for name in names:
        for message in imap.list_label(account, name, limit=TRAINING_CAP):
            if message.id in pending:
                continue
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


def rule_label(rules: Sequence[Rule], sender: str) -> str | None:
    address = parseaddr(sender)[1]
    return next((rule.label for rule in rules if rule.matches(address)), None)


@imap.shared_connections
def sort_inbox(
    account: imap.Credentials,
    rules: Sequence[Rule] = (),
    classify: Sequence[Classify] = (),
    archive_after: timedelta = timedelta(),
) -> None:
    now = datetime.now(UTC)
    names = imap.user_labels(account)
    inbox = imap.list_inbox(account)
    labelled = sqlite.fetch_labelled(account.address)
    rows = {m.id: labelled[m.id] for m in inbox if m.id in labelled}
    try:
        for message in inbox:
            row = rows.get(message.id)
            if row is None or row.rejected:
                continue
            if row.label not in message.labels:
                rows[message.id] = row._replace(rejected=True)
            elif now - row.at >= archive_after:
                imap.apply(account, message.id, remove=("\\Inbox",))
                del rows[message.id]

        fresh = [m for m in inbox if m.id not in labelled and not (m.labels & set(names))]
        pending = {msgid for msgid, row in labelled.items() if not row.rejected}
        allowed = {line.label for line in classify}
        guesses = _predict(_train(account, names, pending) if allowed else None, fresh)
        for message, guess in zip(fresh, guesses, strict=True):
            target = rule_label(rules, message.sender) or (guess if message.unread and guess in allowed else None)
            if target:
                imap.apply(account, message.id, add=(target,))
                rows[message.id] = sqlite.Labelled(target, now, False)
    finally:
        sqlite.store(account.address, rows)


@imap.shared_connections
def label_archive(account: imap.Credentials, rules: Sequence[Rule]) -> None:
    if not rules:
        return
    for found in imap.list_archived_senders(account):
        if label := rule_label(rules, found.sender):
            imap.apply(account, found.id, add=(label,))


@imap.shared_connections
def unread_by_label(account: imap.Credentials) -> dict[str, list[imap.InboxMessage]]:
    """Unread messages for each user label, keyed by label name. Labels with none are omitted."""
    found: dict[str, list[imap.InboxMessage]] = {}
    for name in imap.user_labels(account):
        unread = imap.list_unread(account, name)
        if unread:
            found[name] = unread
    return found


def cycle(account: imap.Credentials, rules: Sequence[Rule], classify: Sequence[Classify], archive_after: timedelta) -> int:
    """Sort the inbox by sender rules and classifier, then return the unread count across user labels."""
    sort_inbox(account, rules, classify, archive_after)
    label_archive(account, rules)
    return sum(len(messages) for messages in unread_by_label(account).values())
