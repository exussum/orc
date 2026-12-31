import hashlib
from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from email.utils import parseaddr
from itertools import starmap
from typing import TYPE_CHECKING

import orc_extras.gmail_sorter
from orc import model as m
from orc.log import ActiveTrigger
from orc.plugins import state_of
from orc_extras.gmail_sorter import imap, sqlite
from orc_extras.gmail_sorter.imap import Head, InboxMessage, Mailbox
from orc_extras.gmail_sorter.model import Account, Classify, Log, Notice, Rule, State

if TYPE_CHECKING:
    from sklearn.pipeline import Pipeline

FAILED = "Failed: {exc}"
UNREAD = "{name}: {count} unread"

CRON_ID = "gmail-sorter-cron"
CRON_NAME = "Gmail Sorter"

GENERAL_THRESHOLD = 0.8
ALPHA = 0.1
MIN_CLASSES = 2
TRAINING_CAP = 100


def schedule_cron(ctx: m.AppContext, crontab: str) -> None:
    ctx.scheduler.cron(_run_cycle, crontab, id=CRON_ID, name=CRON_NAME, queue=m.Queue.FETCH)


def cycle(address: str, password: str, rules: Sequence[Rule], classify: Sequence[Classify], cutoff: datetime, timeout: int) -> set[str]:
    with imap.session(address, password, timeout) as box:
        labels = box.user_labels()
        sort_inbox(box, address, labels, rules, classify, cutoff)
        label_archive(box, rules)
        return {uid for label in labels for uid in box.list_unread(label)}


def sort_inbox(
    box: Mailbox, address: str, labels: Sequence[str], rules: Sequence[Rule], classify: Sequence[Classify], cutoff: datetime
) -> None:
    user = set(labels)
    inbox = box.list_inbox()
    box.apply([mail.uid for mail in inbox if mail.received <= cutoff and mail.labels & user], remove=(imap.INBOX_LABEL,))
    young = [mail for mail in inbox if mail.received > cutoff]
    tracked = sqlite.fetch_labelled(address)
    rows = {mail.id: tracked[mail.id] for mail in young if mail.id in tracked}
    try:
        fresh = [mail for mail in young if mail.id not in rows and not mail.labels & user]
        pending = {mail.uid for mail in young if rows.get(mail.id) in mail.labels}
        for label, group in _targets(box, fresh, labels, rules, classify, pending).items():
            box.apply([mail.uid for mail in group], add=(label,))
            rows |= {mail.id: label for mail in group}
    finally:
        sqlite.store(address, tracked, rows)


def label_archive(box: Mailbox, rules: Sequence[Rule]) -> None:
    if not rules:
        return
    senders = box.list_archived_senders()
    targets: dict[str, list[str]] = defaultdict(list)
    for uid, sender in senders.items():
        if label := rule_label(rules, sender):
            targets[label].append(uid)
    for label, group in targets.items():
        box.apply(group, add=(label,))


def rule_label(rules: Sequence[Rule], sender: str) -> str | None:
    address = parseaddr(sender)[1]
    return next((rule.label for rule in rules if rule.matches(address)), None)


def _run_cycle(payload: None, *, ctx: m.AppContext) -> None:
    state = state_of(ctx, orc_extras.gmail_sorter, State)
    cutoff = ctx.api.local_now() - timedelta(days=state.settings.archive_after_days)
    for account in state.accounts:
        ActiveTrigger.set(m.Trigger(account.name, log_source=Log.GMAIL))
        try:
            unread = cycle(
                account.address,
                ctx.config.secrets.other[account.password_secret],
                [rule for rule in state.rules if rule.account == account.name],
                [line for line in state.classify if line.account == account.name],
                cutoff,
                state.settings.http_timeout,
            )
        except Exception as exc:
            ctx.log.write(m.Text(FAILED, exc=exc))
            continue
        _notify_unread(ctx, account, unread)


def _notify_unread(ctx: m.AppContext, account: Account, unread: set[str]) -> None:
    notified = dict(state_of(ctx, orc_extras.gmail_sorter, State).notified)
    if not unread:
        notified.pop(account.address, None)
        _store_notified(ctx, notified)
        return
    digest = _digest(unread)
    if notified.get(account.address) == digest:
        return
    _store_notified(ctx, notified | {account.address: digest})
    ctx.api.notify(
        m.Text(UNREAD, name=account.name, count=len(unread)),
        m.Notification(("gmail-unread", account.name), f"https://mail.google.com/mail/?authuser={account.address}"),
    )


def _store_notified(ctx: m.AppContext, notified: dict[str, str]) -> None:
    with ctx.plugin_state as states:
        states[orc_extras.gmail_sorter] = state_of(ctx, orc_extras.gmail_sorter, State)._replace(
            notified=tuple(starmap(Notice, notified.items()))
        )


def _digest(unread: set[str]) -> str:
    return hashlib.md5("\n".join(sorted(unread)).encode(), usedforsecurity=False).hexdigest()


def _targets(
    box: Mailbox,
    fresh: Sequence[InboxMessage],
    labels: Sequence[str],
    rules: Sequence[Rule],
    classify: Sequence[Classify],
    pending: Collection[str],
) -> dict[str, list[InboxMessage]]:
    heads = box.heads([mail.uid for mail in fresh])
    targets: dict[str, list[InboxMessage]] = defaultdict(list)
    unmatched: list[InboxMessage] = []
    for message in (mail for mail in fresh if mail.uid in heads):
        if label := rule_label(rules, heads[message.uid].sender):
            targets[label].append(message)
        elif message.unread:
            unmatched.append(message)
    allowed = {line.label for line in classify}
    if unmatched and allowed:
        guesses = _predict(_train(box, labels, pending), [heads[mail.uid] for mail in unmatched])
        for message, guess in zip(unmatched, guesses, strict=True):
            if guess in allowed:
                targets[guess].append(message)
    return targets


def _train(box: Mailbox, labels: Sequence[str], pending: Collection[str]) -> Pipeline | None:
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


def _text(head: Head) -> str:
    return f"{head.sender} {head.subject} {head.excerpt}"
