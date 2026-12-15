# Sequential mute release, 404 peer recovery, live status and diagnostics

Commands and original permission/two-factor gates remain unchanged. This
revision changes **mute-list cleanup**; ban cleanup keeps its previous
three-request batches and scoped storage semantics. No core, session,
credentials, owner settings, API privileges or RPC-governor edits.

## Observed numeric-lookup 404 and the recovery path

The phone's automatic owner report now confirms 368/368 failures at
`resolve_user: NotFoundError / 404 / NOT_FOUND`, before any unmute request.
The installed SPlusthon numeric `PeerUser` resolver uses cached peers first,
then `GetUsersRequest(InputUser(uid, access_hash=0))` on a miss. A 404 there
must not be treated as proof that the group member has disappeared. The prior
cleanup implementation had no alternate identity source after this failure.

`mute_peer_recovery.Resolver` keeps the normal successful typed-user path.
Only on the observed 404 does it lazily load **the current channel's restricted
participants**, using `GetParticipantsRequest(ChannelParticipantsBanned(''))`.
This is NOT a Recent/all-members scan. It matches participant user IDs with
full server User entities, then keeps only IDs already present in the stored
mute-list snapshot. It requires genuine usable access hashes via normal
`utils.get_input_peer(..., check_hash=True)` and matching user identity. No
zero-hash guesses, renamed-username guesses or arbitrary new moderation targets.

Finish the filtered snapshot before mutating any of its users, so successful
releases cannot shift later pagination offsets. Read at most 200 rows/page,
60 pages, six seconds/page and eighteen seconds for the entire recovery.
The current target gets an extra eighteen seconds of outer deadline while
one-time recovery remains possible; ordinary AdminActions deadlines remain.
Already completed/protected IDs are removed from the resolver's wanted set.

After the first numeric 404, use the recovered peers or cache-only memory/
session APIs for later targets. Do not repeat the failing GetUsers lookup for
every stored ID. Recovery is attempted at most once per job, never on generic
ValueError, auth failure, permissions failure or FloodWait. A recovery FloodWait
stops the job; malformed/incomplete/repeating pages, unusable or min User
entities, missing row/entity matches and wrong peer types fail closed. Discard
partial snapshots after failure/timeout. Missing users stay in the local list.

A failed recovery adds a distinct private diagnostic stage:
`بازیابی شناسه از فهرست محدودشدگان همین گروه`. A successful recovery is not
counted as an unsuccessful release and does not produce a false error report.
All live formatting, one-by-one execution, background lifetime, private-owner
routing and actual-acknowledgement storage safeguards remain unchanged.

## Execution

The normal router now passes `background=True` to `list_cleanup.start` for
mute clearing, after authorization/two-factor. The shared per-bot guard is
claimed synchronously before task creation. A strong reference is retained
on `bot._mute_cleanup_task`; completion/cancellation releases only that job's
own claim. A stale callback cannot unlock a newer job. The normal dispatcher
returns without awaiting hundreds of users, so its default 90-second handler
deadline cannot cancel the cleanup job. Direct internal callers can still
await completion using the default `background=False` (offline tests and
embedders); that is not the production router mode.

There is **one release worker**, as explicitly requested: take an ID from the
stored manual-mute list, resolve just that user, immediately submit its real
unmute operation, and move straight to the next ID once it finishes. There
is no artificial per-user sleep, only a cooperative zero-duration yield.
No all-members/GetParticipant scan or all-user preflight. The one-time
restricted-only recovery described above is used only after numeric 404. Active counter
is at most one, not an invented high sample number. Status I/O cannot delay
release work. Atomic local writes remain batched per three successful
completions, plus a final partial flush, for storage efficiency.

Reuse the already-resolved group peer. Resolve the current user with typed
`PeerUser(uid)` via SPlusthon memory/session cache first, then its ordinary
lookup on a cache miss. Require a matching InputPeerUser/InputUser; never
guess access hashes, resolve unknown user IDs as groups or fetch the full
member list. User resolution is necessary when that peer is absent from
cache, not a second member scan. One timed request covers this target; the
existing AdminActions action deadline, circuit breaker and transport/governor
limits stay intact. Server refusals cannot be forced to succeed.

Only an affirmative AdminActions result with a nonempty/nonfalse API
acknowledgement counts as a release. Remove only acknowledged IDs in the
current group; retain failed/protected IDs and concurrently added other IDs.
Full existing runtime/spam-punishment lifecycle cleanup is retained. Self
and message-limit-mute protection remain. No claim of atomicity against an
unrelated command re-muting the exact same user concurrently.

FloodWait stops further dequeueing without retrying or bypassing rate limits.
Actual task cancellation settles at most the one current timed operation,
flushes acknowledgements and edits a stopped footer. No automatic resume
on restart; abrupt process death between acknowledgement and commit can
still leave stale local records. Original ban-clearing safeguards are kept,
including preserving other groups' ban lists and manual/message-limit mutes.

## One editable status

Native Bold; header/footer each use a separate native Blockquote. All entity
coordinates use UTF-16 code units. Exactly five adjacent running lines:

```text
● تعداد سکوت شده ها : 𝟯𝟲𝟴
☴ آزاد شده: 𝟬
☴ بـررسی‌شده: 𝟬/𝟯𝟲𝟴
☴ در حـال آزاد شدن : 𝟬
☴ تـعداد در صف آزاد شدن : 𝟯𝟲𝟴
```

Edit that same returned message, coalesced every 1.5 seconds while running
and once finally; no blank lines, dividers or Markdown markers. Await the
initial send in its own task with `DISPATCH_ACTIVE_VAR=False`, so production
wrappers return a real editable reference rather than enqueueing/returning
None. Restore the context afterward. Configured photo overlay behavior is
retained. Slow/failed status I/O cannot hold up unmute work. No replacement
message spam if edits fail; status FloodWait disables further status edits.

Checked counts finished attempts, including locally invalid/duplicate records;
queued counts unattempted users. Failed/stopped work is not labeled released.
Append `پاکسازی انجام شد✅` in a final adjacent quoted line on success;
otherwise append the appropriate honest failure/cancellation warning. Retained
protected entries are listed separately.

## One private diagnostic report per unsuccessful job

`mute_cleanup_diagnostics.FAILURE_SINK` is a task-local ContextVar active only
around that cleanup's current target. AdminActions records self protection,
circuit-open refusal, absent/false acknowledgement, RPC exceptions and its
inner action timeout before returning False. The worker records resolution,
outer timeout, invalid-record, persistence and cancellation failures. Ordinary
moderation calls outside this context do not gain report side effects.

At job end, aggregate counts and failure causes into **one send attempt** to
the **current configured global owner only**. Status-send/edit failure also
qualifies for a diagnostic, even when releases succeeded. Success/only-protected
jobs do not produce an error DM. No per-user report spam.

Resolve the recipient with the existing `resolve_private_owner_peer`, validate
a matching private-user identity, and recheck global ownership after resolution
before sending. No hard-coded owner/group-owner/username fallback. Send with
plain parse mode. If private delivery is forbidden, the owner is unavailable,
resolution fails or transport fails, write a safe local delivery-failure class;
never post diagnostic contents publicly or retry endlessly. DM delivery itself
cannot be guaranteed when the server forbids it.

The bounded report contains group ID, counters, human-readable failure stages,
sanitized exception class names, numeric RPC codes and a finite allowlist of
RPC error identifiers. It does **not** include raw exception bodies, tracebacks,
request reprs, access hashes, user lists, message content, tokens, .env or
session data. At most twelve displayed distinct causes and 3400 characters.
This reveals the actual code path/failure class without asking the user for
terminal screenshots, but does not invent an explanation for older failures
whose logs are unavailable.

## Source backups and tests

Latest pre-edit source-only backup/base hashes in each repository:
`backups/runtime/before-mute-404-peer-recovery/` (Git-ignored). Previous
`before-owner-mute-diagnostics/` backups remain. Source edits are
independently applied; divergent cores remain untouched. No user/runtime data,
.env or sessions are deleted or replaced.

- 17 new `test_mute_cleanup_diagnostics.py` cases: real GroupDispatcher deadline
  reproduction with continuing background work, sequential order, synchronous
  duplicate guard, stale callbacks, cancellation-before-start, one aggregate
  report, real AdminActions refusal/timeout details, raw-secret exclusion,
  boundedness, current-owner-only private delivery, owner changes, wrong/group
  peers, DM failure without public fallback, and no error report for success.
- 44 retained/adapted cleanup cases in `test_list_cleanup.py` and
  `test_live_mute_cleanup.py`. Prior concurrent-mute expectations are explicitly
  changed to requested sequential semantics; ban expectations remain unchanged.
  Router tests explicitly await the registered background task before checking
  final mute state. These three dedicated files total **61** cases.
- 21 new `test_mute_peer_recovery.py` cases exercise the installed fork's
  real UserMethods resolver, actual TL request resolution and byte serialization
  with a no-network backend. The 368-user cold-cache/404 reproduction requires
  one failing GetUsers call, two restricted-only pages, then 368 sequential
  EditBanned requests with genuine server-provided matching hashes. It also
  covers cross-group/non-target isolation, RPC failures, missing server users,
  one-shot recovery failure diagnostics, FloodWait, min/missing/wrong-type
  entities, malformed/repeating pages, time/page bounds and no auth retry.
  All four dedicated cleanup test files now total **82** cases.
- Expanded 19-file regression selection: **477 passed per repository**, one
  known unrelated shutdown test deselected. Includes normal list routing,
  message limits, two-factor gate/router, self shield, owner global kick,
  shutdown/admin regressions, name kick, outgoing RPC lifecycle, per-chat
  concurrency, low-latency queues and numeric reporting. The excluded
  `test_native_admin_real_role_check_and_revocation` expects numeric chat vs
  the existing resolved Channel at line 492. Two previously observed violator
  test-double unawaited-coroutine warnings are unrelated and not hidden.

No live account/phone deployment, production timing or server-state audit has
been performed. The later automatic report identifies numeric peer resolution
as the failure stage for all 368 users; the installed fork's cold-cache route
and its correction are reproduced offline. The filtered recovery API's actual
availability and user entities on the phone still require production execution.
Pull and restart each bot after verified publication.
