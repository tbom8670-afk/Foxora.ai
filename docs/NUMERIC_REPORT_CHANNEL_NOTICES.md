# Numeric profile reports and recurring channel notices

## Reporting only

`modules/numeric_marker_report.py` observes group messages before the subscription
and outgoing-message gates. It does not delete, mute, ban or automatically warn.
There are no owner, admin, VIP or bot-account role exemptions. Private messages
and channel-authored posts (rather than real users) are not scanned. Existing
political-topic reporting and owner-private warning replies are unchanged; a
message matching both independent rules can produce both reports.

Each observation checks the sender's combined first/last name, biography, and
message or caption. Unicode compatibility/digit-value folding handles Persian,
Arabic, full-width, mathematical styles, superscript/subscript and circled
18/19. Combining decorations, tatweel and invisible format marks are ignored.
Numeric boundaries prevent 2018, 119 and 190 from matching; this does not guess
missing digits, replace letters or join ordinary spaces/punctuation.

Only matching fields are included: `کاربر : …`, optional `نام : …`, optional
`بیوگرافی : …`, optional `پیامش : …`, then always `لینک پیامش : …`.
A missing username falls back to the stable user ID. Long fields are excerpted
around an actual match within the service's UTF-16 message limit. Message links
use the existing `https://splus.ir/c/<channel_id>/<message_id>` convention with
the **current source message**, even for name/bio-only matches. For genuine
non-channel chats the pre-existing link helper returns `در دسترس نیست` rather
than inventing a URL.

Delivery uses the current global owner's validated private-user peer, with an
authority recheck after resolution. Report mappings contain IDs, not contents,
and reuse the existing owner reply path. Source content is sent literally with
`parse_mode=None`, not interpreted as markup.

Biography lookup is background-only and uses `bio_link_service.fetch_about`,
the shared 45-second profile cache and single-flight RPC infrastructure. At
most one uncached profile lookup starts per second; three observations can be
processed concurrently. A missing/inaccessible profile does not imply a match
or discard known name/text matches. Transient failures back off per user for
15 seconds; a flood result pauses new uncached lookups for at least 60 seconds.
Cached profiles remain usable. Service governor policies still apply.

The queue is bounded at 1024 tasks, recent replay keys at 4096 entries / five
minutes. Overflow is logged rather than allocating unbounded work or blocking
moderation. Repeated identical message updates are suppressed; changed text or
caption can be observed again. This is not a background scan of all members:
profiles are checked when their users send group messages. Profile privacy,
service errors, backpressure or a process crash can prevent some reports.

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

Offline tests: `tests/test_numeric_marker_report.py`,
`tests/test_channel_notices.py`, plus the unchanged existing reporting, group
power/expiry/subscription, name-ban and message-send/queue regression suites.
No live account was used for verification. Pulling the source is not a live
deployment: stop the old process, pull the correct repository, and restart it.
Source-only pre-edit core backups are under
`backups/runtime/before-numeric-report-channel-notices/` (ignored by Git).
