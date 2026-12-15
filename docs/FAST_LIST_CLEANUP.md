# Current-group list cleanup and live mute status

Commands and router permission/two-factor gates are unchanged. The latest
change affects **mute-list clearing only**; ban-list clearing retains its
previous bounded batch implementation. No core, RPC governor, session,
credential, owner or group-settings changes are needed.

## Mute status layout

One initial message, then edits to that exact message. Native Bold over the
text, a native Blockquote over the header, and a separate Blockquote over the
terminal footer. No Markdown markers, blank lines or divider rules. All
entity offsets/lengths are UTF-16 code units (including mathematical digits
and emoji).

```text
● تعداد سکوت شده ها : 𝟱𝟬𝟬
☴ آزاد شده: 𝟮𝟬𝟬
☴ بـررسی‌شده: 𝟵/𝟱𝟬𝟬
☴ در حـال آزاد شدن : 𝟭𝟳𝟬
☴ تـعداد در صف آزاد شدن : 𝟭𝟬𝟬
```

The above values are typography examples only, NOT a plausible live state.
In real operation, active operations never exceed three. `بررسی‌شده` is the
number of completed attempts/local invalid-or-duplicate entries, not a
separate scan. The denominator is the initial stored-list length. Queued
means not yet started; active includes resolving that target and awaiting
its release. Counters are never invented to imitate the sample values.

On successful completion append exactly one adjacent final quoted line:
`پاکسازی انجام شد✅`. Protected entries are retained and reported separately.
Failures, cancellation, storage errors and FloodWait use an honest warning
footer, not the success footer. Unattempted IDs remain queued in a stopped
status, rather than being mislabeled checked/failed.

Edits are coalesced to at most one every 1.5 seconds while running, plus the
final edit (which can occur sooner). Unchanged text is not edited. Status
network I/O has an eight-second timeout and runs independently of releases;
slow or failed status I/O cannot hold up the first/next user. Send the initial
status with `DISPATCH_ACTIVE_VAR=False` in the status task only, so production
outgoing wrappers return the actual sent message rather than enqueueing and
returning None. This retains transport/governor protections and restores the
context afterward; it does not bypass command authorization. If a command
photo is configured, existing overlay behavior is retained and edits target
that returned message/caption. No replacement-message spam on edit failures.

## Mute throughput and safety

- Start directly from `manual_mute_storage.get_muted_users(chat_id)`. There
  is no GetParticipants/GetParticipant scan, removed-members pagination,
  username preflight, or all-users verification pass.
- Three continuously fed workers, not barriered batches: as soon as any
  worker finishes its user, it starts the next queued ID. A slow first user
  cannot hold up every third user in the list. No task per list entry.
- Reuse an already-resolved group input peer without another resolver call.
- Resolve only the current user, using typed `PeerUser(uid)` so SPlusthon
  checks its memory/session cache first. On cache miss, one normal user
  resolution may be necessary. Require a matching InputPeerUser/InputUser;
  reject self/non-user/mismatched peers. Never invent access hashes, mistake
  a user for a group, or retry an unknown user as a negative group ID/full
  User lookup. Immediately unmute that user after resolution.
- The per-user deadline covers resolution and release. Existing action
  timeout, circuit breaker, RPC governor and rate limits remain unchanged.
- Require affirmative AdminActions and nonempty/nonfalse RPC acknowledgement.
  This is acknowledgement-based, not a post-release participant audit; real
  server state misreporting cannot be excluded without live investigation.
- Self and message-limit-muted users are not released. Clear the complete
  existing runtime punishment lifecycle for confirmed releases. Remove only
  successful IDs from the current group's manual list; failed/protected IDs
  and concurrently added other IDs remain. This is not a general transaction
  against unrelated commands concurrently re-muting the very same user.
- Atomic storage/count persistence per three successful completions, then a
  final partial flush. Stop dequeuing on FloodWait. No automatic retries,
  account switching, process restart or rate-limit bypass.
- Cancellation stops further dequeues, lets only the at-most-three in-flight
  timed requests settle, commits their confirmations, edits a stopped footer
  and propagates cancellation. No orphan workers/status tasks. Abrupt process
  death between server acknowledgement and persistence can still leave stale
  local records; no automatic resume is claimed.

## Ban behavior retained

Three-operation batches; scoped removal of successful IDs, never
`remove_banned_everywhere`. Failed, malformed and protected entries remain.
Ban clearing retains manual/message-limit mutes. Existing plain start/progress/
result replies for bans are intentionally unchanged by the mute-only request.
The shared per-bot guard still prevents overlapping mute/ban list cleanups.

## Backup and offline validation

Source-only pre-edit backup/base hashes for both repositories:
`backups/runtime/before-live-mute-cleanup/` (ignored by Git). Earlier patch
backups remain. No secrets, sessions or runtime user-data backups are made.
Cores remain independently divergent and untouched in this revision.

- `tests/test_live_mute_cleanup.py`: 21 new cases for exact screenshot-style
  text/entities/UTF-16, truthful terminal states, same-message live edits,
  slow-send independence, continuous scheduling despite a held user,
  production dispatch wrapper/context restoration, resolved-chat reuse,
  typed-user validation, single failed lookup without fallback/scanning,
  protected targets, real AdminActions requests, edit failure, FloodWait and
  cancellation.
- `tests/test_list_cleanup.py`: 23 existing cases retained and adapted for
  live mute output and truthful checked/queued semantics. Covers boundedness,
  acknowledgement failures, persistence, cross-group isolation, concurrent
  new other IDs, cancellation and shared guard. These two files total **44**.
- Expanded 17-file regression selection: **439 passed per repository**, one
  known pre-existing shutdown test excluded. Coverage includes list router,
  message limits, two-factor gate/router, self shield, global owner kick,
  shutdown/admin regressions, name kick, outgoing RPC lifecycle, per-chat
  concurrency, low-latency queues and numeric reporting. The excluded
  `test_native_admin_real_role_check_and_revocation` expects a numeric chat
  where the existing handler supplies a Channel at line 492; unrelated to
  this change. Two previously observed unawaited-coroutine warnings occur in
  violator test doubles. No unrelated production fix is included.

No live phone/account session, actual server restriction audit or production
speed measurement has been performed. Network latency, entity cache misses,
RPC-governor contention and rate limits remain real constraints. No fixed
speedup or exact screenshot pixel match across client fonts/themes is claimed.
Pull and restart each bot after verified publication to activate the update.
