# `gmail_sorter` plugin

Sorts Gmail inboxes and reports how much mail is unread. On its `setting cron`
schedule it:

1. Labels each unlabelled inbox message younger than `archive_after_days`, using
   the sender `rule` lines first and then a Naive Bayes classifier trained on the
   account's existing labels, which may only file under the labels its `classify`
   lines allow.
2. Archives inbox mail with any user label once it is `archive_after_days` old.
3. Labels archived mail that has no label when a `rule` matches its sender.
4. Pushes one notification with the unread count across user labels, linking to that account's Gmail inbox, when that set of unread mail differs from the set last notified. It stays silent while the same mail remains unread, and the next notification after a restart repeats the last one.

## Quick start

1. Add `plugin Gmail Sorter orc_extras.gmail_sorter` to `config.ccfg`.
2. Create `plugins/orc_extras/gmail_sorter.ccfg` with one `account` line and any
   `rule` and `classify` lines (see below).
3. Store the account's Gmail app password in the secrets provider
   under the names the `account` line gives.
4. Restart orc.

## Grammar

```
setting <key> <value>
account <name> <address> <password_secret>
rule <account> <sender> <label>
classify <account> <label>
```

| Part                         | Meaning                                                                                                       |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `setting cron`               | When to sort, as five cron fields in `tz`. Required; e.g. `'*/15 * * * *'`.                                   |
| `setting archive_after_days` | Days after arrival when labelled inbox mail is archived; only younger mail gets labelled. Required; e.g. `7`. |
| `setting http_timeout`       | Seconds to wait on the IMAP server. Required; e.g. `120`.                                                     |
| `<name>`                     | Account name; `rule` and `classify` lines refer to it.                                                        |
| `<address>`                  | The Gmail address, written out in the config. Required.                                                       |
| `<password_secret>`          | Secret holding the Gmail app password. Required, non-blank.                                                   |
| `<sender>`                   | Case-insensitive glob matched against the sender address; quote if it has spaces.                             |
| `<label>`                    | `rule`: Gmail label to file matching mail under. Parent labels are not added.                                 |
| `classify <label>`           | A label the classifier may file under, written exactly as in Gmail. One line per label.                       |

## Example

```
setting cron               '*/15 * * * *'
setting archive_after_days 7
setting http_timeout       120

account alice alice@gmail.test GMAIL_APP_PASSWORD

rule alice "*@linkedin.com"        LinkedIn
rule alice "*@americanexpress.com" Amex

classify alice Notices
classify alice Interviewing/Recruiter
```

## Behaviour

- The cron runs on the `setting cron` schedule on the fetch queue. Each account is processed
  in turn, in one IMAP session on its All Mail folder. A failure is written to the activity log and the next account still runs.
- Only unlabelled inbox mail younger than `archive_after_days` is labelled: the
  first matching `rule`, read or not, otherwise the classifier, which only labels
  unread mail it is at least 80% sure of.
- The classifier trains on every label so the others compete, but a guess is
  used only when a `classify` line names it. With no `classify` lines for an
  account, only `rule` lines label its mail.
- Inbox mail with any user label is archived once it is `archive_after_days`
  old, counted from when Gmail received it. Who added the label does not matter: the
  plugin, you, or a Gmail filter.
- Remove the plugin's label before then and the message stays in the inbox: the
  plugin does not label it again. Unlabelled mail is never archived.
- The plugin remembers what it labelled in the `orc_gmail_sorter` sqlite table
  while the message is younger than `archive_after_days`. A row is deleted once
  its message leaves the inbox or reaches that age, so the table only holds
  recent inbox mail.
- A label the plugin added stays out of the classifier's training until the
  message reaches `archive_after_days` or you change the label.
- Archived mail with no user label is labelled by `rule` lines only, where it
  sits; it does not come back to the inbox, and the classifier never sees it.
  Each archived message is checked once while orc runs, so a rule label you
  remove from archived mail stays off until orc restarts.
- The classifier trains only when there is unread mail no `rule` matched, and
  scikit-learn loads at that first training, not at startup.
