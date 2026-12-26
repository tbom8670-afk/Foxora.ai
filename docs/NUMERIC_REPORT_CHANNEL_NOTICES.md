# Recurring channel notices

> The former passive 18/19 numeric-marker reporting (`modules/numeric_marker_report.py`) was removed entirely; it no longer observes messages or sends reports.

## Five-hour channel notice

`modules/channel_notices.py` runs independently of message arrival. It loads
registered groups, verifies the active/power state and checks expiry, then
rechecks eligibility immediately before sending. Unregistered, inactive,
powered-off, expired or malformed groups do not receive announcements.

Exact body, with no empty lines:

```text
🔸کانال اصلی روباه
https://splus.ir/ai_fox
🔸کانال های راهنما
• https://splus.ir/Plunfox
• https://splus.ir/Plunfox2
```

Each heading has both `MessageEntityBold` and `MessageEntityBlockquote`, with
UTF-16 offsets; links are plain URLs. The first due time is five hours after an
active group is first discovered (poll interval: 60 seconds), then each delivery
slot is five hours apart. Network load and group count can add delay. A group
that becomes inactive is skipped; an overdue slot may be sent after reactivation
if it is still eligible. There is no catch-up burst for missed intervals.

An isolated runtime SQLite database, `channel_notices.sqlite3`, stores only the
normalized group ID and next due time. Existing group settings, sessions,
owner data, environment and user databases are not overwritten. An atomic slot
reservation before sending prevents duplicate delivery on concurrent scheduling,
restart or ambiguous send failure. The conservative trade-off is that a failed
or interrupted attempt can skip that interval; it is not retried immediately.
A service FloodWait also stops the current group sweep and backs off.

The startup task is idempotent and uses `bot.client` on every delivery so the
existing supervisor can replace the client without creating duplicate timers.
No new sessions, credentials, login flow or external dependencies are needed.

## Verification and deployment

Offline tests: `tests/test_channel_notices.py`, plus the unchanged existing reporting, group
power/expiry/subscription, name-ban and message-send/queue regression suites.
No live account was used for verification. Pulling the source is not a live
deployment: stop the old process, pull the correct repository, and restart it.
Source-only pre-edit core backups are under
`backups/runtime/` (ignored by Git).
