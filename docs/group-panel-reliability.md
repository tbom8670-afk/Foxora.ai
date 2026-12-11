# Group panel and RPC reliability fixes

## Behaviour
- Section 4 of the admin menu includes the group-panel command. Its description
  is bold; the command is both bold and blockquoted.
- Captionless images reach the owner panel before text-only/media-only exits.
  Both photo messages and image documents are accepted. Temporary files are
  removed even after download/upload failure or cancellation.
- Photo updates use InputChannel for channel/supergroup APIs and the basic-chat
  API for basic groups. A server rejection is not reported as success.
- Bio text is sent unchanged: line breaks, spaces, tabs, Persian/Arabic letters,
  digits, emoji and other Unicode characters are not normalized. The server bio
  is read back and compared before success is reported. The API accepts a plain
  about string, not message formatting entities: bold/blockquote styling cannot
  be transferred into the group description by this API.
- Owner authorization is rechecked for every panel interaction. Busy state and
  flow state are scoped by group and owner; concurrent writes are not duplicated.

## Admission and execution
- Background reads across heavy/poll/resolve leave one normal connection slot
  available, within the existing connection limit (where total_limit > 1).
- Owner-panel info reads and file transfers may use existing critical capacity
  only inside the explicitly authenticated panel context. History and member
  scans stay low priority. Background detachment clears the interactive context.
- Queue admission is bounded separately from network execution. Defaults:
  BOT_RPC_QUEUE_TIMEOUT_S=30; BOT_RPC_READ_WATCHDOG_S=25 (read timeout + 5).
  Username resolution keeps its own 8-second queue/network timeout.
  Update catch-up admission is exempt from the generic queue deadline.
- Existing normal RPC network deadlines remain in connection_guard. The governor
  fallback cancels stuck holders, and idempotently frees their permit if needed.
  Watchdog timeouts do not kill queue workers; sync errors use the library-safe
  update-loop translation. Real external cancellation is preserved.
- Panel actions have a 45-second total bound; photo actions have 120 seconds.
  Writes are not automatically retried on panel timeout: inspect actual group
  state before repeating, because a timed-out write may have reached the server.
- edit_permissions adapts embed_links to embed_link_previews when the installed
  library declares the latter. Permission flags are not silently dropped.
- Foxora2 gains the resolve lane/admission watchdog implementation needed for
  these bounds, while retaining its existing admin circuit-breaker behaviour
  and its configured send/delete noncritical ceiling.

## Deployment
In each repository on the actual bot host, back up runtime data, then run:

```sh
git pull --ff-only origin main
python -m pip install -r requirements.txt
```

Restart the existing bot process using its normal service/tmux procedure; do not
start a duplicate instance or delete the session/runtime data. Only the server
operator can verify real Soroush permissions and API availability end to end.
