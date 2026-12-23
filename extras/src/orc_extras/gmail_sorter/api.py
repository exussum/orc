from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import datetime
from email.utils import parseaddr
from typing import TYPE_CHECKING

from orc_extras.gmail_sorter import imap, sqlite
from orc_extras.gmail_sorter.imap import Head, InboxMessage, Mailbox
from orc_extras.gmail_sorter.model import Classify, Rule

if TYPE_CHECKING:
    from sklearn.pipeline import Pipeline

GENERAL_THRESHOLD = 0.8
ALPHA = 0.1
MIN_CLASSES = 2
TRAINING_CAP = 100


def _text(head: Head) -> str:
    return f"{head.sender} {head.subject} {head.excerpt}"


def _train(box: Mailbox, labels: Sequence[str], pending: Collection[str]) -> Pipeline | None:
    # sklearn takes seconds to import on the Pi: load it at the first training, not at boot.
    from sklearn.feature_extraction.text import CountVectorizer, TfidfTransformer
    from sklearn.naive_bayes import MultinomialNB
    from sklearn.pipeline import Pipeline

    examples = {label: [uid for uid in box.list_label(label, TRAINING_CAP) if uid not in pending] for label in labels}
    texts = box.heads(list(dict.fromkeys(uid for uids in examples.values() for uid in uids)))
    pairs = [(_text(texts[uid]), label) for label, uids in examples.items() for uid in uids if uid in texts]
    if len({label for _, label in pairs}) < MIN_CLASSES:
        return None
    model = Pipeline([("vect", CountVectorizer()), ("tfidf", TfidfTransformer()), ("class", MultinomialNB(alpha=ALPHA))])
    model.fit([doc for doc, _ in pairs], [label for _, label in pairs])
    return model


def _predict(model: Pipeline | None, heads: Sequence[Head]) -> list[str | None]:
    if model is None:
        return [None] * len(heads)
    proba = model.predict_proba([_text(head) for head in heads])
    return [str(model.classes_[row.argmax()]) if row.max() >= GENERAL_THRESHOLD else None for row in proba]


def rule_label(rules: Sequence[Rule], sender: str) -> str | None:
    address = parseaddr(sender)[1]
    return next((rule.label for rule in rules if rule.matches(address)), None)


def _targets(
    box: Mailbox,
    fresh: Sequence[InboxMessage],
    labels: Sequence[str],
    rules: Sequence[Rule],
    classify: Sequence[Classify],
    pending: Collection[str],
) -> dict[str, list[InboxMessage]]:
    heads = box.heads([m.uid for m in fresh])
    targets: dict[str, list[InboxMessage]] = defaultdict(list)
    unmatched: list[InboxMessage] = []
    for message in (m for m in fresh if m.uid in heads):
        if label := rule_label(rules, heads[message.uid].sender):
            targets[label].append(message)
        elif message.unread:
            unmatched.append(message)
    allowed = {line.label for line in classify}
    if unmatched and allowed:
        guesses = _predict(_train(box, labels, pending), [heads[m.uid] for m in unmatched])
        for message, guess in zip(unmatched, guesses, strict=True):
            if guess in allowed:
                targets[guess].append(message)
    return targets


def sort_inbox(
    box: Mailbox, address: str, labels: Sequence[str], rules: Sequence[Rule], classify: Sequence[Classify], cutoff: datetime
) -> None:
    user = set(labels)
    inbox = box.list_inbox()
    box.apply([m.uid for m in inbox if m.received <= cutoff and m.labels & user], remove=(imap.INBOX_LABEL,))
    young = [m for m in inbox if m.received > cutoff]
    tracked = sqlite.fetch_labelled(address)
    rows = {m.id: tracked[m.id] for m in young if m.id in tracked}
    try:
        fresh = [m for m in young if m.id not in rows and not m.labels & user]
        pending = {m.uid for m in young if rows.get(m.id) in m.labels}
        for label, group in _targets(box, fresh, labels, rules, classify, pending).items():
            box.apply([m.uid for m in group], add=(label,))
            rows |= {m.id: label for m in group}
    finally:
        sqlite.store(address, tracked, rows)


def label_archive(box: Mailbox, rules: Sequence[Rule], scanned: set[str]) -> None:
    if not rules:
        return
    senders = box.list_archived_senders(scanned)
    targets: dict[str, list[str]] = defaultdict(list)
    for uid, sender in senders.items():
        if label := rule_label(rules, sender):
            targets[label].append(uid)
    for label, group in targets.items():
        box.apply(group, add=(label,))
    scanned.update(senders)


def cycle(
    address: str, password: str, rules: Sequence[Rule], classify: Sequence[Classify], cutoff: datetime, scanned: set[str], timeout: int
) -> set[str]:
    """Sort the inbox by sender rules and classifier, then return the ids of unread mail under user labels."""
    with imap.session(address, password, timeout) as box:
        labels = box.user_labels()
        sort_inbox(box, address, labels, rules, classify, cutoff)
        label_archive(box, rules, scanned)
        return {uid for label in labels for uid in box.list_unread(label)}
