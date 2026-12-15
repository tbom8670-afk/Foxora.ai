# Owner-facing slowness messages disabled by default

The owner requested no more `گزارش کندی شدید ربات` or
`گزارش تجمیعی کندی ربات` private messages.

`SlowProcessMonitor` now defaults to `owner_notifications=False`. Production
constructors in both preserved, divergent cores omit this parameter, so both
bots remain silent after pulling this revision and restarting.

- No severe-report queue entries, owner resolution or report RPCs by default.
- No severe/summary reporter tasks are started by `start()` or `record()`.
- Both `flush_batch()` and the shared `_send()` also enforce the switch, so
  a direct call or queued event cannot bypass the preference.
- Legacy threshold/cooldown/environment settings cannot re-enable these DMs.
- Lightweight internal aggregation, trimming, timing data and all unrelated
  logging remain intact. Aggregates stay bounded without reporter workers.
- Crash/error reporting, numeric/security reporting and the private mute-list
  failure diagnostic are separate and unchanged.

Explicit internal constructor opt-in remains available for compatibility and
unit tests, but no production call opts in. Existing delivery-algorithm tests
now opt in explicitly; five additional tests verify default severe/summary
silence, no RPC attempts, no task creation, old settings not re-enabling DMs,
bounded internal data and blocking a previously queued report after disabling.
The two performance-monitor test files total 14 passing cases.

Source-only pre-edit backups/base hashes for each repository are retained at
`backups/runtime/before-disable-slow-owner-reports/` (Git-ignored). No core,
.env, session, owner settings or runtime user-data edits are involved.

Expanded regression run: 491 passed per repository, one known unrelated
shutdown Channel-vs-numeric-ID test deselected. Two existing violator-test
unawaited-coroutine warnings remain documented; no unrelated fix is included.

Publication is not phone deployment. The currently running old bot can still
send performance notices until it is updated and restarted. Existing messages
are not deleted. No live account/session was used for validation.
