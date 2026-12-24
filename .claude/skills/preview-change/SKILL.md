---
name: run-local-server
description: Shows orc changes working on the local dev server (localhost:8000, stub providers). Use whenever the user asks to spin up, run, start, restart, stop or check the local server, or wants to see a page or template change working in the app. Finishes every edit first, then starts the server once through dev-server, then checks the pages itself.
---

# See a change on the local orc server

Runs in the main conversation. The `dev-server` agent (Haiku) starts and stops the server; this skill decides when to call it and checks the result. Stubs only; real house: `live-house-devices`. Routes, pages, queues: `codebase` (`map.md`).

## Order
1. **Finish every edit first**, follow-up fixes included. Never start or restart the server between edits.
2. **Then ask the `dev-server` agent to start it once, as the last step.** It stops a running server first, so it's also the restart. Wait for its report before checking pages. No reloader: any template or Python change needs it; static JS/CSS is served from disk, but the stylesheet only rebuilds on start. Add `seed-snapshot` for a populated snapshot on the system page or log. Make no edits after this call.
3. **Check the pages yourself** at the URL it reports, and tell the user what you saw; tests alone don't close a UI change. Pages: `/`, `/device/`, `/schedule/`, `/presence/`, `/system/`, `/log/`.
4. **More edits after looking:** back to step 1, then ask the `dev-server` agent to start once more when they're all done, and wait for its report before checking pages.
5. **Done:** ask the `dev-server` agent to stop when the user is finished or asks.

`dev-server` reports the server didn't come up: relay its log lines and the matched cause; don't call it again until something has changed.

## Notes
- Pause/enable and run-now are plain GETs: `/api/schedule/<queue>/<id>/pause?paused=1|0`, `/api/schedule/<queue>/<id>/run`. Restore anything toggled.
- Seeded snapshot: system page Internals → Status (both accordions start collapsed); log: `/log/`.
