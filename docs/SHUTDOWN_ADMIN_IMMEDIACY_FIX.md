# Immediate registered-admin permissions and shutdown worker recovery

## Reported symptoms

- A user could be present in registered-admin storage (and get the duplicate
  registration response), yet some commands remained denied until later.
- `خاموشی گروه` accepted its duration and confirmed scheduling, but could fail
  to lock at the due time.

These are separate paths. This change does not alter `ربات خاموش`, subscription
power controls, time-input semantics, or the recent numeric/channel features.

## Reproduced defects

### Stale local authorization

`handlers.message_handler._has_group_management_permission` returned a cached
positive **or negative** decision for 45 seconds before consulting the local
role stores. Admin registration/removal did not invalidate it. Ownership changes
could also leave grants/denials stale.

The helper now consults the existing mtime-cached local stores on each decision.
There is no new network call. Its bounded snapshots remain available for
existing diagnostics/cleanup, but are never an authorization source. This
provides immediate grants AND immediate revocations; native-admin exemption
caches do not become registered-command permissions.

### Shutdown left permanently executing after a worker timeout

The scheduler marks a due record `executing` before placing it in its queue.
The queue's outer 60-second timeout could cancel `_execute_group_shutdown`,
which re-raises cancellation; the queue then reports `TimeoutError` outside
that function's normal exception handler. No failure callback was installed.
The record could remain `executing` indefinitely because due collection skips
that state. Unexpected errors outside the inner RPC try block had the same
problem. The 60-second outer budget was also shorter than the sum of the
existing bounded peer/read/lock/notification operations.

Both queue submission paths now install a guarded failure callback. A transient
outer failure persists `retry_pending` with backoff and the existing maximum of
three attempts; a permanent error or exhausted retries persists `failed`.
Callbacks only affect the same schedule ID while it is still executing. They
cannot overwrite a replacement or revive cancelled/completed work. Queue
future exceptions are retrieved even when the central scheduler does not wait
for workers. The outer watchdog is 120 seconds; inner RPC deadlines stay at
25 seconds. This is not a deliberate 120-second delay before execution.

The normal retry path reads the real server rights before acting. If a timed-out
request already locked the group, recovery records `already_locked` without
sending a second lock edit. Existing actual-lock verification, rights snapshots,
permissions, restart recovery, input formats and visible success templates are
unchanged. No lock is simulated by deleting users' messages.

## Verification

`tests/test_shutdown_admin_regressions.py` covers:

- immediate promotion and duplicate-registration handling;
- immediate demotion and registered-owner changes;
- group-ID aliases, username changes and group isolation;
- no command permission granted merely by a native-role cache;
- the real registration/duplicate/demotion message-handler routes;
- outer queue timeout followed by successful recovery;
- unexpected worker setup failure;
- retry exhaustion;
- a timeout after the server already applied the lock, without a duplicate edit;
- late callbacks against cancelled/replaced/completed schedules;
- autonomous retry and execution with no new group messages.

The first eight regression cases were run before the fix and all failed; they
passed after the fix. The tests simulate API responses and timers, not a live
Soroush account. These code defects are demonstrated, but no device logs were
available to prove that they explain every real-world missed deadline. Network
outages, missing bot rights or Android suspending the process can still prevent
an on-time remote lock.

The existing `test_native_admin_real_role_check_and_revocation` already failed
before this change: its assertion expects the numeric chat ID while the native
role helper receives the resolved `Channel` object. It is left unchanged rather
than modifying unrelated native-admin policy to satisfy that old assertion.

Final selected pytest runs passed **473** cases for Foxora.ai and **458** for
Foxora2 (main suite plus additional send/admin/protection suites); the one
pre-existing raw-ID/Channel assertion above was explicitly deselected in the
final main run after being observed both before and after this change. All
15 new regression cases passed on both repositories. Two older standalone
scripts were also run: `test_native_admin_check.py` reports 57 passes / 3
failures, and `test_admin_commands.py` reports 13 passes / 20 failures. The
same failures were reproduced on unmodified HEAD in an isolated baseline:
stale TTL/source assertions in the former, and a fake bot missing
`is_spam_locked` in the latter. No unrelated production fixes or test
expectation changes were made to hide those baseline failures.

## Deployment and safety

Source-only pre-edit backups of the two changed production files are in
`backups/runtime/before-shutdown-admin-immediacy-fix/` in each repo (Git-ignored).
The targeted patch is applied separately to each repository. No `.env`, session,
owner/config contents, group data or existing database is overwritten or reset.
No database migration or external dependency is added.

Stop the old process, pull the appropriate repository, and restart with the
usual command. Existing active/interrupted schedules use the existing restart
recovery; records already marked failed are not silently reactivated. Recreate
an affected failed schedule and test `خاموشی گروه` with `1 دقیقه` in a test
group where the bot really has lock permission. Registered admins should be able
to use their allowed commands immediately after registration, without a wait.

If a live test still fails, collect only the relevant non-secret log lines:
`[GROUP_SHUTDOWN]`, `LOCK RPC`, and `group_shutdown TIMEOUT`. Never send sessions,
credentials, environment files or full private user databases.
