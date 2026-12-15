# Live biography reaction repair (both bots)

## Reproduced source defects

Five new regression cases failed before edits (`/home/user/live-bio-reproduced-before.log`):

- A clean per-group link record prevented the same user's next check for up to
  the six-hour storage TTL.
- A separate 45-second about cache hid a newly added link.
- The profile-word snapshot could reuse a clean result for a minute.
- Completing a background link read did not moderate the original message;
  another message from that user was required.
- The profile-word guard fetched fresh native-admin status even for clean bios.

Subsequent tests exposed another bypass: simple greetings and other early-return
routes never reached the late link gate. Live link admission now precedes those
routes. These are demonstrated code paths, not a phone-side latency benchmark or
proof of a specific production RPC failure.

## Changes

- Live recheck windows default to 10 seconds (`BIO_LIVE_RECHECK_SECONDS`, bounded
  2–15). The six-hour storage/scan configuration is not overwritten, but cannot
  stop a live user's recheck for hours. The live about-cache caller supplies the
  short TTL; other user_profile_cache clients keep their default TTL contract.
  Multiple cache layers, role reads and network/flood delays still mean this is
  not a promise of a server refresh exactly every ten seconds.
- Link checks expose a joinable per-group/user task instead of starting a new
  drain coroutine on each message. Each service allows two independent profile
  readers; existing RPC governors and transport/flood protection remain intact.
  Configured link RPC pacing is retained before request starts, not as a
  post-result sleep delaying reaction. Queue+read lifetimes are bounded to 45 seconds. Queued tasks/continuations are
  capped at 400; overload can defer a user until their next message, never create
  unbounded tasks or fabricate successful reads.
- A completed background read continues handling its original source message,
  without replaying routing, commands, games, trackers or ownership operations.
  At most one delayed source message per kind/group/user is retained while a
  check is pending; subsequent messages use fresh evidence once available.
- Link admission starts before greeting/command/media early returns. Application
  waits for the original handler to finish, avoiding duplicate actions if normal
  message-content moderation already handled that event.
- The existing complete warning/threshold/delete/punish branch was relocated
  into a frozen-source-context closure and reused by both the normal path and
  deferred link result. Its AST body is identical to the pre-edit branch except
  for event-claim and delayed-current-state guards. The configured warning
  threshold, punishment mode, tracker resets, warning template, admin protection,
  moderation queue and cleanup callbacks are NOT replaced by a new policy.
- Profile words/channel matches use their existing guard, configured lists,
  matcher and mute durations. Watched users' fresh reads now happen in a bounded
  continuation rather than holding the command handler indefinitely. Permanent
  channel-penalty policy remains unchanged.
- Clean profile-word messages no longer trigger a fresh native-role lookup.
  A real match still requires current native-admin verification, and unknown
  roles/errors remain protected. Positive link checks retain their verified
  native-role/exemption metadata. The standard moderation branch still performs
  the final current-role check before action.
- Deferred actions recheck active/not-expired/not-disabled group state, current
  feature enablement, registered authority/VIP/global owner/bot protection and
  source user identity. Expired/stale/failed reads are not evidence. A shared
  short-lived source-message claim prevents double warning/mute across link and
  word paths; the profile-word/channel continuation has priority for that event.
- Full-user and about caches are client-scoped. One client's response cannot
  satisfy another client's same numeric user ID. Same-client simultaneous
  consumers/groups still coalesce. Forced snapshot waiters share a just-completed
  fetch and honor the existing error cooldown instead of serial force-RPCs.
- Supplied full-user IDs, when present, must match the requested sender. Channel
  fallback resolution no longer invents access_hash=0 when no hash is known.
  Profile deletion uses the existing canonical group-peer helper, never a
  positive numeric group ID interpreted as a private user.

No `.env`, session, owner record, custom phrase list, database or group setting
was manually replaced/reset. Normal check-result writes remain part of the
feature. No bulk-member scan or new performance private message was enabled.
Source-only pre-edit backups/base hashes are in the ignored directory
`backups/runtime/before-live-bio-reaction-fix/` in both repositories.

## Validation

`tests/test_live_bio_reaction.py` adds 30 assertions-based cases. They cover:
clean→new-link rechecking for the same user; source-message enforcement without
a second message; custom bio words; greetings; current VIP/admin/unknown-role,
disabled/inactive/expired states; removed-link safety; read-error recovery;
independent slow/fast users; five groups sharing one RPC; two-client isolation;
forced single-flight/cooldown; bounded task lifecycle; event deduplication and
word-before-link priority. One case uses the installed SDK's real UserMethods,
GetFullUser TL request resolution and byte serialization against an offline
backend. Ten earlier profile-fetch recovery tests are retained.

Known baseline tests are not concealed: the AI pre-edit focused selection had
9 failures/123 passes. Five status tests were cross-client cache contamination
and now pass. Four older handler tests still fail with their original native-
role-unaware test doubles (warning/duplicate/first-live-link/clean-RPC-count
cases). They were already failing before this change; production role protection
was not weakened to make those doubles pass. New handler tests explicitly supply
verified ordinary roles and separately assert native/unknown-role protection.

Phone execution and live network timings are unverified. If the server refuses
profile access, returns errors or throttles requests, no reliable immediate
biography decision is possible; do not punish on missing data. Without a message
or another supported event, a changed profile is not automatically observable.
After publication, pull and restart each bot. Do not remove sessions or reset
stored groups/filters to apply this source-only update.

Final expanded isolated regression:
- Foxora.ai: **753 passed, 5 deselected, 2 existing warnings**.
- Foxora2: **738 passed, 5 deselected, 2 existing warnings**.
- Both: **40 dedicated passing cases** (30 new live cases + 10 retained recovery).
- The five exclusions are the four bio-handler baseline cases described above
  and the prior native-admin Chat-vs-numeric assertion. The two warnings are
  existing violator coroutine test-double warnings.
- AI has 15 extra prior profile-reply delivery tests not present in Foxora2;
  its queue-aware _send and Foxora2's divergent existing _send were preserved,
  not overwritten wholesale. All other previously selected 595 cleanup/kick/
  mute/security regressions remain in the expanded selections.

Logs: `/home/user/live-bio-final-ai.log`,
`/home/user/live-bio-final-foxora2.log`, `/home/user/live-bio-dedicated.log`.
