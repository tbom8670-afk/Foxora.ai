# Faster current-group mute/ban list clearing

Commands remain `پاک لیست سکوت` and `پاک لیست اخراج`. Their original router
permission checks and two-factor gate remain in place. No other command is
routed to this worker.

## Changes

- At most **three** release operations in flight per bot; one list cleanup
  (across both kinds/groups) per bot at a time. Awaited by the router, not a
  detached or automatically resumed job. No task is allocated per list entry.
- Immediate start reply and progress replies at most once per five seconds,
  followed by the existing final count format. Send failures do not invalidate
  completed moderation results. Each reply has an eight-second deadline.
- Resolve the chat once; reuse the resolved peer. Bulk unban resolves an input
  user peer rather than fetching a full User solely for name logging.
- Require an affirmative AdminActions result; `False`, `None`, exceptions and
  timeouts do not count as releases. Bulk RPCs also reject absent/false server
  acknowledgements. This is acknowledgement-based, **not** a follow-up server
  participant audit; API misreporting cannot be ruled out.
- Remove only acknowledged successful IDs, in batches of at most three, from
  the **current group's** storage. Do not clear the whole group list and do
  not call `remove_banned_everywhere` for this workflow. Failed, malformed,
  self-protected and message-limit-protected entries remain. Concurrently
  added *other IDs* remain; this is not a general transaction/lock against
  unrelated moderation commands racing on the very same user.
- Manual mutes get a single atomic JSON write per successful batch. Existing
  scoped ban batch storage supports SQLite and JSON. Full runtime release
  lifecycle is retained; spam-count persistence occurs once per batch, not
  once per user. Normal non-bulk lifecycle calls retain their default behavior.
- Mute-list clearing does not release message-limit-muted users. Ban-list
  clearing retains a manual/message-limit mute, and does not clear that user's
  muted runtime lifecycle while removing the group's ban record.
- FloodWait ends the operation after the current three-operation batch. No
  automatic retry, account change or protection bypass. Other unattempted IDs
  stay in storage. Existing circuit breaker and action timeouts remain.
- Cancellation finishes only the current bounded, timed batch and commits its
  acknowledgements, then propagates cancellation and releases the local guard.
  An abrupt process kill between the server response and local commit can
  still leave stale local entries, as before; there is no automatic resume.

## Scope and backup

Independently patched both repositories' divergent cores; no full-file core
copy. Source-only pre-edit backups and base hashes are under
`backups/runtime/before-fast-list-clear/` (ignored by Git). No credentials,
.env, sessions, owner settings or user runtime data are included in backups
or intentionally changed by this patch. New implementation/tests/doc files
are identical between repositories.

## Offline validation

- `tests/test_list_cleanup.py`: **23 cases** covering bounded overlap, one
  chat resolution, batched saves, truthful counts, false/absent acknowledgements,
  timeout, FloodWait, protected mutes/self, cross-group isolation, concurrently
  added other IDs, send failure, duplicate guard, resolution failure,
  cancellation, malformed/duplicate IDs, and actual AdminActions RPC requests.
- Expanded 16-file regression selection: **418 passed**, with the known
  pre-existing `test_native_admin_real_role_check_and_revocation` excluded.
  Including it produces the same known Channel-vs-numeric-chat assertion failure
  at `tests/test_group_shutdown.py:492`. Two pre-existing unawaited-coroutine
  warnings occur in violator test doubles. No unrelated production fix made.
- Coverage includes normal list router/formatting, message limits, two-factor
  gate/router, self shield, global owner kick, shutdown/admin regressions,
  name kick, outgoing RPC lifecycle, per-chat moderation concurrency, low
  latency queues and numeric reporting. Counts include the 23 dedicated tests.
- Synthetic latency-only comparison in the development sandbox: 120 fake
  10 ms RPCs, sequential 1.228 s vs bounded cleanup 0.459 s (**2.68x**). The
  bounded measurement includes local batch writes, whereas the simple serial
  loop does not; this is a reproducible design illustration, **not** a measured
  production speedup. Network latency, existing RPC governor serialization,
  API rate limits, entity cache misses and device storage affect real speed.

No live account/session, phone deployment, actual group restriction audit or
production timing has been performed. Pull the corresponding branch and
restart each bot to activate the patch.
