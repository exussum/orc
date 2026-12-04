# `calendar` plugin

Turns the next few hours of one or more iCal feeds into spoken alerts: a
short attention tone a couple of minutes before each event and the event's
title read aloud when it starts, with a phone notification that opens the
meeting link. A feed with a `theme` fires only while that theme is active.

## Quick start

1. Add `plugin Calendar orc_extras.calendar --section scene` to `config.ccfg`.
2. Create `plugins/orc_extras/calendar.ccfg` with the settings block and one
   `feed` line per calendar (see below).
3. Store each feed's secret iCal URL in the secrets provider under the name
   the `feed` line gives it.
4. Restart orc. The feeds are read on the `cron` schedule, and every event
   in the window becomes two jobs on the schedule page.

## Grammar

```
setting <key> <value>
feed <name> <secret> [<theme>]
```

| Part       | Meaning                                                                                |
| ---------- | -------------------------------------------------------------------------------------- |
| `setting`  | One of the keys below; every key is required.                                          |
| `<name>`   | The feed's name, prefixed to each event id so two feeds can share an event.            |
| `<secret>` | The secret holding the feed's iCal URL; declared as a URL, so a bad one fails startup. |
| `<theme>`  | Optional, default none. The theme the feed's events may run in, e.g. `'work day'`. Without one, they run under any theme. |

| Setting           | Meaning                                                                        |
| ----------------- | ------------------------------------------------------------------------------ |
| `backend`         | `orc_extras.calendar.dal.ical` fetches real feeds; `...dal.stub` returns none. |
| `cron`            | When to refresh the feeds (five fields, in `tz`).                              |
| `window_hours`    | How far ahead each refresh looks.                                              |
| `max_events`      | Cap on events taken from one feed per refresh.                                 |
| `warning_minutes` | Lead time for the warning tone before each event.                              |
| `http_timeout`    | Seconds to wait for a feed.                                                    |

## Example

```
setting backend         orc_extras.calendar.dal.ical
setting cron            '10,25,40,55 8-21 * * *'
setting window_hours    20
setting max_events      50
setting warning_minutes 2
setting http_timeout    120

feed default ICS_URL
```

Recurring events are expanded; all-day events are skipped.

## Behaviour

- A refresh replaces the scheduled set: events that left the feed are
  cancelled, new ones are added, and the rest keep their jobs. Every feed is
  scheduled whatever the theme. When a job runs, it returns without doing
  anything if its feed has a theme that isn't the current one.
- The warning job plays the default alert sound at `ATTENTION` severity.
  The alarm job logs the title under the `calendar` source, speaks it at
  the same severity, and pushes a notification whose click opens a page at
  `/api/calendar/choose/events` showing that event as a card; the log line
  carries a 🔗 to the same page before the title. The alarm also records the
  event in memory, and it stays on the choose page under
  `Last hour` for an hour. Events skipped by their theme are not recorded. The card's button opens
  the event's Google Meet, Zoom or Teams link when one is found in the
  event, and that day in Google Calendar otherwise. An event with no
  meeting link whose location is a street address (a number and a comma,
  no link) gets a Google Maps embed above its button.
- The `Calendar` button on the page its `--section` names opens
  `/api/calendar/choose/`, a card for every event still to come on the
  schedule, grouped by day.
