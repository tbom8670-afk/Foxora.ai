# Global-owner `کیک` command

## Scope explicitly selected

Implemented on Foxora.ai and Foxora2, independently. Each instance accepts only
its **current global owner**, authenticated by numeric sender ID through the
existing `owner_check.is_global_owner` authority. A group owner, registered
admin, native admin or VIP cannot invoke it merely because of that role.

```text
کیک @username
کیک username
کیک 123456789
کیک ۱۲۳۴۵۶۷۸۹
```

This is an immediate execution command, not a confirmation menu. It may be sent
in the bot's private chat or a group, including the owner's outgoing userbot
messages. A non-owner message is not consumed by this feature and continues
through normal moderation. Existing `بن`, `اخراج`, name-ban, two-factor command
lists and all other permission rules are unchanged.

The destination snapshot contains only **registered, currently active,
non-expired groups** of that bot. Inactive/expired/unregistered groups and new
groups activated after the snapshot are not silently added. Eligibility is
rechecked after awaited reads immediately before each ban.

For this command alone, the target's registered group ownership, registered
admin status and VIP status are deliberately **not exemptions**, as selected.
The global owner and the bot account always remain protected. The command never
demotes a real platform admin or bypasses service permissions: a native admin
or creator is attempted only through the ordinary ban API, which may refuse.
That refusal is counted as failure, not success. No existing exemptions for
other commands or automatic moderation are changed.

## Runtime corrections after the 13-group failure screenshot

The screenshot establishes successful initial target resolution and 13 failed/
unknown group outcomes. It does not expose which read/write failed; no exact
production cause is inferred without diagnostic data.

- Group resolution now has a job-local, bounded dialog-metadata recovery for
  missing/404 numeric channel peers. Read only up to 2,000 dialogs for twenty
  seconds, retain genuine full Channel peers matching the initial active group
  IDs, and never guess access hashes, join chats, treat user IDs as channel IDs,
  or perform a member-list scan. A mismatch in an explicitly resolved channel
  remains a hard error. Dialog recovery is at most once, not once per group.
- A `GetParticipantRequest` 404 is not proof that the target is absent. For
  this **explicit global-owner permanent-ban command only**, a 404 permits the
  ordinary permanent-ban request with the already-validated target and channel
  identities, after rechecking owner/self/eligibility. This may establish a ban
  even when membership is unknown, consistent with the requested permanent ban
  across active groups. A separate summary row states how many such membership
  reads were unavailable. Explicit UserNotParticipant remains absent; malformed
  or mismatched participant metadata, generic errors, permissions/auth failures
  and timeouts are NOT converted into this fallback.
- Reuse the already validated target InputPeerUser in force_ban_user, while
  retaining the resolved User for name/username metadata. Do not resolve the
  same full User again for every group.
- Only this command opts into force_ban_user(strict_ack=True). Absent/false
  ban acknowledgements do not count as successful or create local ban records.
  Existing callers of ban_user/force_ban_user retain their default semantics.
- A task-local diagnostics sink captures circuit refusals, ban exceptions,
  inner deadlines and empty/false acknowledgements before they become False.
  Read failures record their actual stage as well. Send one bounded, sanitized
  diagnostic to the current global owner's validated private peer on failure;
  never post it to the source/destination groups. It contains stages, counts,
  failed-group IDs, exception classes and numeric/allowlisted RPC codes, not raw
  exception bodies, tokens, access hashes or session data. Owner changes/wrong
  peers and private-send failures cannot redirect the report publicly.
- Source replies await actual transport outside dispatch's enqueue-and-return-
  None context; transport governors, rights and replay protections remain.

Platform-native admin/creator restrictions are not bypassed and no admin is
silently demoted. A real server refusal still fails and is reported accurately.
No auto-retry of a possibly applied destructive call, no automatic resume.

## Identity and membership safety

Resolve the target once, bind it to a positive user ID and a matching concrete
`InputPeerUser`, and use that same identity throughout the job. Reject channels,
groups, deleted users, mismatched IDs/usernames, ambiguous tokens and unresolved
peers. Never guess an access hash or substitute a display name for a username.
If SPlusthon cannot resolve a numeric ID because the account/entity is unknown
to the current session, report failure rather than ban a guessed identity.
Bot identity must be known or successfully resolved before any ban.

For each selected group, resolve and validate the channel's exact identity,
then issue one narrow `channels.GetParticipantRequest` for the target. There is
no `GetParticipantsRequest`, member-list download or full-group scan. Proven
members, including presently muted/restricted members, can be attempted.
Explicitly departed/non-members are skipped; existing view-message bans are
counted separately. Unknown/mismatched participant metadata is fail-closed.
Only a 404 from this read has the explicit-owner fallback described above.

A legacy basic chat that cannot support this narrow channel lookup is reported
as an error; the feature does not silently replace the lookup with an unbounded
full membership scan. Platform permissions, session entity availability and
network health still constrain what can be done.

The action uses `AdminActions.force_ban_user`, not `ban_user`, so a group's
"mute instead of ban" setting cannot turn this explicit command into a mute.
The action, with strict acknowledgement and a pre-resolved target peer for this
command, sends a permanent view-message ban (`until_date=None`,
`view_messages=False`) and records successful bans in the existing group ban
storage. No separate future-global-ban policy is installed, and no future group
is automatically banned by this command. Existing per-group permanent bans
retain their normal behavior.

## Execution, reporting and replay handling

- One background job per bot; different source commands cannot launch parallel
  mass-ban jobs in that instance. The normal message receiver is not blocked
  while the job processes groups.
- Process groups sequentially, with bounded read/action timeouts and pacing.
  Recheck global-owner authority and owner/self target protection after awaited
  membership work and before every destructive call.
- Send an acknowledgement and a final summary to the command source. If source
  replies fail, use only the validated current global owner's private peer as
  fallback. Never notify all destination groups or invent a recipient.
- Report selected groups, confirmed successful permanent bans, already-banned
  targets, absent users, changed/inactive groups, failures/unknown results and
  unprocessed groups separately. Do not claim that every group succeeded.
- A propagated FloodWait or timeout stops the sweep without automatically
  retrying a possibly applied ban. A false result is counted as failed/unknown,
  not success. Other group-specific failures do not block later groups.
- Ignore edited and forwarded command messages. Source message IDs are required.
  A dedicated runtime SQLite database (`owner_global_kick.sqlite3`) atomically
  claims `(owner_id, source_chat_id, source_message_id)` before executing. A
  replay is not rerun even after a restart. It stores IDs, timestamps, status and
  numeric result counters, not command contents, passwords or credentials.
- A crash can leave an incomplete request; there is deliberately no automatic
  destructive resume. Inspect actual results before sending a **new** command.
  An explicit new message may start a new check; do not edit/replay the old one.

## Verification and deployment

`tests/test_owner_global_kick.py` covers 66 offline cases, including authorization,
source types/outgoing messages, numeric/Persian/username inputs, strict identity
and group-peer validation, self/owner protection, native/muted targets, active
and expiry gates, changing authority/settings, replay persistence, one-job
concurrency, failure accounting, FloodWait/timeout, fail-closed disk/identity
errors and the real force-ban path under a mute-mode setting.

Final verification on **each** repository: the selected main regression suite
passed 432 tests (including the 66 new cases). A separate security/send suite
passed 117 tests (also including those 66 cases). These counts overlap and must
not be added as unique tests. The main suite explicitly deselected the existing
`test_native_admin_real_role_check_and_revocation` raw-ID-versus-resolved-Channel
assertion already reproduced before the preceding shutdown fix; no production
policy or old test expectations were changed to hide that baseline failure.

Source-only backups of the original, divergent core files are in each repo's
Git-ignored `backups/runtime/before-owner-global-kick/`. Only a small isolated
route is added to each core, after the existing passive reports and before the
source-group subscription gate. Existing recent report, channel notice,
shutdown/admin-immediacy fixes and security modules are preserved.

No session, `.env`, owner identity, group settings or existing database is
replaced or reset. No new dependency or live login is needed. Source changes
and offline tests do not prove a live ban on a phone. Stop the old process,
pull the correct repository and restart with the usual command before testing.

## Additional offline runtime regression

`tests/test_owner_global_kick_runtime.py`: **20 new cases** using the installed
fork's actual UserMethods group resolution, ChatMethods.edit_permissions, TL
request resolution and byte serialization against a no-network backend. Cases
cover 13 cold-cache groups, membership-404 fallback, empty/false acknowledgements,
native permission refusal and detailed diagnostics, owner revocation/group
changes before write, mismatched participant data, min/wrong/absent dialog
entities, bounded recovery, current-owner-only DM delivery, send failure/no
public fallback, secret-body exclusion, non-404 read errors and one-time full
target resolution. Existing **66** owner-kick tests remain, totaling **86**.

Expanded regression selection: **511 passed per repository**, with the one
known pre-existing `test_native_admin_real_role_check_and_revocation` excluded
(Channel-vs-numeric chat assertion). The two prior violator test-double coroutine
warnings remain. Selected coverage includes all mute cleanup/404 recovery,
owner diagnostics, message limits, two-factor, self shield, shutdown/admin,
name kick, transport/concurrency, numeric reporting and disabled slow-report
notifications. Those performance DMs remain disabled.

Source-only pre-edit backups/base hashes in both repositories:
`backups/runtime/before-global-kick-runtime-fix/` (Git-ignored). The divergent
cores, owner records, .env, sessions, databases and group settings are not edited.
The source-message replay database remains intact: send a **new** `کیک` message
after updating; a previously claimed message is intentionally not replayed.

No live session/phone execution or server-state audit has been performed. The
runtime simulations demonstrate the corrected paths, not proof that the phone's
13 groups have already been banned. Pull and restart both bots after publication.
