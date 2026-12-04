# `gmail_sorter` plugin

Sorts Gmail inboxes and reports unread counts per label. Every 15 minutes it:

1. Files each unread inbox message under a label, using the sender `rule` lines first
   and then a Naive Bayes classifier trained on the account's existing labels.
2. Logs a line per label with its unread count.

Read messages, and messages already carrying the `skimmer/ack` label, are left alone.

## Quick start

1. Add `plugin Gmail Sorter orc_extras.gmail_sorter` to `config.ccfg`.
2. Create `plugins/orc_extras/gmail_sorter.ccfg` with one `account` line and any
   `rule` lines (see below).
3. Store the account's Gmail app password in the secrets provider
   under the names the `account` line gives.
4. Restart orc.

## Grammar

```
setting <key> <value>
account <name> <address> <password_secret>
rule <account> <sender> <label>
```

| Part              | Meaning                                                                     |
| ----------------- | --------------------------------------------------------------------------- |
| `setting cron`    | When to sort, as five cron fields in `tz`. Required; e.g. `'*/15 * * * *'`. |
| `setting wait_days` | Days an unread message with no rule match stays in the inbox before the classifier may file it. Required; e.g. `7`. |
| `<name>`          | Account name; `rule` lines refer to it.                                     |
| `<address>`       | The Gmail address, written out in the config. Required.
| `<password_secret>` | Secret holding the Gmail app password. Required, non-blank.               |
| `<sender>`        | Case-insensitive glob matched against the sender address; quote if it has spaces. |
| `<label>`         | Gmail label to file matching mail under. Parent labels are not added.      |

## Example

```
setting cron      '*/15 * * * *'
setting wait_days 7

account alice alice@gmail.test GMAIL_APP_PASSWORD

rule spence "*@linkedin.com"        LinkedIn
rule spence "*@americanexpress.com" Amex
```

## Behaviour

- The cron runs on the `setting cron` schedule on the fetch queue. Each account is processed
  in turn. A failure is written to the activity log and the next account still runs.
- Only unread mail is sorted. Once a message is read it stays where it is.
- A `rule` match wins over the classifier and files the message on the next run.
- The classifier only looks at unread mail that matches no rule and is at least
  `wait_days` old, and only files mail it is at least 80% sure of.
- Unread mail already labelled with a user label keeps it; the plugin files mail under
  its one label and removes `\Inbox` when it files a message.
- Rule order is priority order. When a message carries several user labels, it
  keeps the one whose first `rule` line comes earliest and loses the rest.
  Labels no rule names rank after those, with a child kept over its parent.
