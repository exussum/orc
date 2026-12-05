# `gmail_sorter` plugin

Sorts Gmail inboxes and reports how much mail is unread. On its `setting cron`
schedule it:

1. Labels each unlabelled inbox message, using the sender `rule` lines first
   and then a Naive Bayes classifier trained on the account's existing labels,
   which may only file under the labels its `classify` lines allow.
2. Archives what it labelled once the label has stood for `archive_after_days`.
3. Labels archived mail that has no label when a `rule` matches its sender.
4. Pushes one notification with the unread count across user labels, when it is not zero.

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

| Part              | Meaning                                                                     |
| ----------------- | --------------------------------------------------------------------------- |
| `setting cron`    | When to sort, as five cron fields in `tz`. Required; e.g. `'*/15 * * * *'`. |
| `setting archive_after_days` | Days a message the plugin labelled stays in the inbox before it is archived. Required; e.g. `7`. |
| `<name>`          | Account name; `rule` and `classify` lines refer to it.                      |
| `<address>`       | The Gmail address, written out in the config. Required. |
| `<password_secret>` | Secret holding the Gmail app password. Required, non-blank.               |
| `<sender>`        | Case-insensitive glob matched against the sender address; quote if it has spaces. |
| `<label>`         | `rule`: Gmail label to file matching mail under. Parent labels are not added. |
| `classify <label>` | A label the classifier may file under, written exactly as in Gmail. One line per label. |

## Example

```
setting cron               '*/15 * * * *'
setting archive_after_days 7

account alice alice@gmail.test GMAIL_APP_PASSWORD

rule alice "*@linkedin.com"        LinkedIn
rule alice "*@americanexpress.com" Amex

classify alice Notices
classify alice Interviewing/Recruiter
```

## Behaviour

- The cron runs on the `setting cron` schedule on the fetch queue. Each account is processed
  in turn. A failure is written to the activity log and the next account still runs.
- Only unlabelled inbox mail is labelled: the first matching `rule`, read or
  not, otherwise the classifier, which only labels unread mail it is at least
  80% sure of.
- The classifier trains on every label so the others compete, but a guess is
  used only when a `classify` line names it. With no `classify` lines for an
  account, only `rule` lines label its mail.
- The message keeps `\Inbox` for `archive_after_days` after it was labelled, then
  it is archived.
- Remove or change the label before then and the plugin leaves that message
  alone for good.
- Mail you labelled yourself is never touched.
- The plugin remembers what it labelled in the `orc_gmail_sorter` sqlite table.
  A row is deleted once its message leaves the inbox, so the table never holds
  more than the inbox does.
- Labels still waiting out `archive_after_days` are left out of the classifier's
  training until they are kept.
- Archived mail with no user label is labelled by `rule` lines only, where it
  sits; it does not come back to the inbox, and the classifier never sees it.
