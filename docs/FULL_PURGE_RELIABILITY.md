# Full-purge start, pagination and lifecycle repair

Scope: the explicit registered-owner/admin `پاکسازی کامل` / confirmation flow
only. No changes to routing, global queues, ban/mute actions, owner data, group
configuration, authentication, sessions or other bots. Both repositories receive
the same small full_purge-only production changes, preserving divergent cores.

## Evidence before edits

Nine of ten initial new regression cases failed on the published source; saved
output: `/home/user/full-purge-reproduced-before.log`. This establishes source
bugs, **not** the exact failing RPC of an unseen live phone execution:

1. Filtering protected command/status IDs before advancing the history cursor
   incorrectly treated a protected-only page as end of history.
2. A transient read error terminated the sweep without retrying that cursor.
3. Dispatch's real reply wrapper returned None after enqueueing; the full-purge
   service needed the actual sent ID to protect/edit its status message.
4. A final status exception could escape before clearing the active-chat slot,
   blocking subsequent attempts in that process.
5. False delete acknowledgements counted as success; missing acknowledgements
   left failures unrepresented when verification was disabled.
6. Nonadvancing history responses could hit the page guard with no error reason.
7. Permission was checked on the initial command but not on confirmation.

Additional source review found short/full-negative cache keys were compared as
plain strings, while the handler commonly passes positive Chat.id. That misses
a real cached InputPeerChannel and feeds a positive group number to user
resolution. The normal group-peer helper now handles canonical group keys;
cached peer type and exact destination identity are validated before any RPC.

## Implementation

- Advance on raw IDs, including protected-only pages. Reject nonadvancing pages.
  The page guard now fails explicitly instead of reporting completion.
- Retry transient history timeouts/network failures and bounded FloodWaits from
  the same cursor (three attempts). Keep bounded retries, do not loop forever on
  permission/auth errors or bypass native server restrictions.
- Network read/delete deadlines are 75 seconds, allowing the SDK's automatic
  waits of up to 60 seconds. UI edits retain a separate ten-second deadline.
- Deletion stays in the purge's own batches, at most 100 IDs, with its existing
  idempotent deletion retries/bad-ID isolation. None, False and empty response
  sequences, or sequences containing None/False, are not counted as success.
- Verification now walks through history end, not a five-page/500-ID sample;
  errors propagate explicitly. `verified=False` means zero remaining is NOT a
  certified empty history. Unknown remaining counts are labeled unknown in the
  private diagnostic. API acknowledgements are not a server-state audit; final
  verification is limited to history visible to this bot.
- Do not silently discard deletion-worker exceptions. Pending IDs are retained
  for the existing retry rounds and failure accounting.
- Status errors cannot abort deletion; active state is released in a nested
  finally even on final edit/unlock failure or cancellation. The final edit gets
  one attempt even if running-status edits exhausted their three-error budget.
- Await source replies with dispatch's enqueue-only context temporarily off,
  restoring it afterward. This is local; transport governors remain installed.
  The background purge inherits an explicitly awaited-I/O context as well.
- Do not start destruction without an actual editable/protectable status ID.
  Failed confirmation delivery clears that pending request; failed start-status
  delivery retains confirmation for a retry. Do not duplicate a timed-out send.
- Reserve the chat before awaiting start-status transport; combine reservation,
  tracked-task and core-running checks to prevent simultaneous confirmations
  launching duplicate work. Clear reservations in finally. Completed-task
  callbacks cannot remove a newer task's tracking entry.
- Recheck registered management permission on confirmation, after status send,
  and at background job start. Existing two-factor gates are untouched.
- On incomplete operation or undelivered final status, attempt **one** sanitized
  private report to the current global owner's verified private peer. Include
  group ID, verified/unknown completion and bounded stage/class/RPC-code counts;
  exclude raw exception messages, tokens, hashes, session data and message text.
  No diagnostic fallback to groups. These are operational failure reports, not
  the disabled performance/slow-report notifications.

A process kill, phone shutdown, bot restart, revoked permissions or inaccessible
server history can still interrupt/prevent a purge. There is no unsafe automatic
resumption of old destructive commands after restart. Submit a new command and
confirm it. This repair does not claim that live group history has already been
cleaned or that every server restriction can be bypassed.

## Validation

- `tests/test_full_purge_reliability.py`: 31 adversarial cases, including the
  actual dispatch reply wrapper, status-send failure/retry, confirmation races,
  revoked permission, cancellation, slot recovery, wrong cached peers,
  verification errors, missing delete/edit acknowledgements and private-report
  destination/sanitization checks.
- `tests/test_full_purge_sdk_runtime.py`: four cases using the installed SDK's
  actual UserMethods, MessageMethods.get_messages/delete_messages, history
  iterator, TL request resolution and byte serialization against an offline
  backend. 2,300 sparse history IDs, protected status, a mid-history connection
  failure with the same wire offset retried, and negative deletion responses.
  Only channel GetHistory/DeleteMessages requests, never user/private deletion.
- All 20 existing full-purge pytest cases retained. The legacy suite's 148
  counter-based checks are also asserted through its driver so pytest cannot
  silently treat failed legacy checks as passes.
- Dedicated result: **55 pytest cases passed**, and **148/148 legacy checks**.

Source-only pre-edit archives and SHA256/base manifests are in the Git-ignored
`backups/runtime/before-full-purge-reliability-fix/` in both repositories.

Expanded isolated regression: **595 passed per repository**, one known
pre-existing native-admin Chat-vs-numeric assertion excluded, and the same two
pre-existing violator coroutine warnings. Includes global kick, mute/404
recovery, two-factor, name kick, media/manual purge, concurrency, numeric
reporting and disabled slowdown notifications.

An initial parallel run encountered shared `~/.test` temporary-file collisions
from legacy test imports. Re-runs use a unique per-process
`SOROUSH_BOT_DATA_DIR_TEST` (instance-specific override) so the two repositories
cannot write the same test runtime. No application-storage change is needed.
The extra `test_user_message_purge.py` module was also checked independently:
20 pass / two censored-name handler cases fail identically both on this tree
and on an untouched detached worktree at pre-edit `76fcf06`. These are not
reported as successes and are outside this full-purge-only fix.
