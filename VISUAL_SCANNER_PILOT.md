# Visual scanner pilot — Foxora.ai only

This is **off by default** in every group. A global owner, registered group
owner, or ID-registered admin of that group can send `اسکنر روشن` or
`اسکنر خاموش`. The switch is persistent per group. Authorized users can
send `لاگ اسکنر` IN THE GROUP; a bounded text-only diagnostic report for
that group is sent privately to the canonical global owner. No images,
OCR transcripts, session secrets or filesystem paths are included. If the
private message cannot be delivered, the group sees an explicit failure.
Diagnostics reset when the bot process restarts. No bans, deletions,
strikes or outgoing cloud API requests are used by this feature.

## On the actual Android/Termux device

Install native dependencies from Termux's **main** repository; the X11
OpenCV/Qt dependency is NOT required. The `nudenet==3.4.2` package supplies
only its bundled `320n.onnx` weights. The bot's Pillow + NumPy adapter loads
that model directly through Termux's ONNX Runtime, without importing
`nudenet` itself (which requires cv2). Keep this in the same Python
environment that runs the bot:

```sh
pkg update
pkg install python-numpy python-pillow python-onnxruntime tesseract ffmpeg
python -m pip install --no-deps 'nudenet==3.4.2'
python -c 'from PIL import Image; import numpy, onnxruntime; print("native imports OK")'
tesseract --list-langs  # fas and eng must both be present
```

If `fas` is missing, install the official `fas.traineddata` from
`tesseract-ocr/tessdata_fast` into `$PREFIX/share/tessdata/`.
**Do not use `from nudenet import NudeDetector` as an installation test:**
that upstream wrapper imports cv2. With the updated Foxora.ai code:

```sh
python -c 'from modules.nudenet_onnx_pillow import NudeDetector; NudeDetector(); print("scanner ready without cv2")'
```

If an import fails, do not turn on scanning: troubleshoot packages *on the
actual phone*. This deployment environment cannot test Android native code.

## Boundaries

Background jobs are limited to one total; up to two media messages can wait
in a bounded queue. Further scans are **skipped** and appear as `busy_drop`
in the private diagnostics. Up to 2 MiB of each message's
photo/GIF/MP4 metadata is accepted, with a 12-megapixel decoded still limit.
Up to five frames are sampled from GIFs (Pillow) or short videos
(FFmpeg); no complete-video verdict is implied. The current profile photo
is checked only if SPlusthon returns a downloadable photo to this bot;
profile video/animation is NOT implemented. Per-group/user/profile checks
are cached 20 minutes; a particular user/source warning is rate-limited to
once per hour. Missing OCR/model/media or server access => no punishment.

Output scores mean model *confidence for an explicit body-part detection*,
not percentage of nakedness. Text checks are a small pilot term list, not a
comprehensive Persian moderation policy. False positives/negatives are
expected. Inspect results manually before expanding this to enforcement.

## Live test sequence

1. Pull the latest `Foxora.ai/main`, restart the bot and send `اسکنر روشن`
   in the test group (once for that group, if not already enabled).
2. Post **one** small JPG or GIF from a separate user account. Wait up to
   45 seconds, then send `لاگ اسکنر` in the SAME group as its registered
   owner/admin. Read the report in the global owner's private chat.
3. `media_seen=0` means SPlusthon didn't expose supported photo/document
   metadata at this hook. `download_error` means the server/API download
   failed. `analyzed` with `no_match` means frames were checked but the
   detector/OCR did not cross the pilot threshold (65% for explicit body
   parts). A warning is deliberately NOT guaranteed for every nude image.
4. If the owner has not opened the bot's private chat, private delivery may
   fail; the group gets an explicit error. The in-group confirmation is not
   evidence that the actual image was flagged.

## Why an explicit image may have no warning

`آستانهٔ آزمایشی تشخیص برهنگی: ۶۵٪` is only a CONFIGURED threshold,
**not a finding**. If the owner's log says `دانلود موفق: ۰` and
`تحلیل انجام‌شده: ۰`, the model never saw the image. The new download
adapter tries SPlusthon raw `message.media`, then the full message, then
the message/event download method; it also retries profile photos using
a refreshed user entity. The private log records only method names,
exception **classes** and numeric RPC codes, never raw exception text,
images or OCR transcripts. The pilot never deletes user messages, even
when a test warning is generated.

## Server RPC 422: dedicated authenticated file connection

The live pilot on the user's Termux returned `RPCError 422` from
`SPlusthon.download_media` for both images and GIFs and from
`download_profile_photo`. This means **zero bytes were downloaded**, so the
configured 65% threshold was never evaluated. SPlusthon's default file
iterator uses the main message sender when the file DC has the same numeric
DC ID. This repository already has an authenticated media-only sender for
uploads (`modules/splusthon_upload_fix.py`). When the normal download returns
422, the pilot now attempts bounded `upload.GetFileRequest` chunks through
that media-only sender, using the **same logged-in bot account**. It never
falls back to an unauthenticated endpoint or sends image data to an outside
service. If the server does not advertise a `media_only` DC, the owner-only
log records `MediaDcUnavailable` instead of pretending that download worked.

This route has offline tests, but media-only downloads are **NOT yet verified
on the live Soroush/Termux account**. Pull, restart, send a fresh small photo,
wait, and use `لاگ اسکنر` in the same group to read the result in the
canonical global owner's private chat. The pilot still does not delete media.

### `MediaDcUnavailable` diagnosis

The label alone was ambiguous. The next private report distinguishes:
`config_unavailable` (could not read server DC config),
`no_advertised_media_dc` (config has no `media_only` DC), and
`media_connection_unavailable` (a media-only DC exists but an authenticated
sender could not connect). None proves that files are downloadable, and
none authorizes guessing a media server address. Similar GetFile 422 behavior
has been reported upstream in SoroPy issue #11 without a verified fix.

### Experimental TCP file-edge fallback (not yet validated on this bot)

For the observed `connect_OtherError_RPC400` WebSocket-upgrade failure, the
scanner alone can try a separate TCP-full file-edge connection using the same
DC's already-authorized account key. This follows the independently documented
routing in FNC-Splus `src/fnc_splus/engine.py`: file DCs 1–5 use
`im-server-1.splus.ir`, 6 uses `im-server-2.splus.ir`, and 8 uses
`im-server-3.splus.ir`. It does not try arbitrary DCs, use another account,
read or export keys to logs, transmit content externally, or send file RPCs on
the primary message sender. Each connection has an 8-second upper bound and is
closed after the bounded download; the existing 2 MiB cap still applies. The
owner report labels successes `tcp_file_dc`, and failures use whitelisted error
classes only. This is a protocol hypothesis for SPlusthon on Termux; successful
file download still requires live testing with a fresh small image.

The advertised `media_only` option can belong to a different DC from the
current account session. It cannot be used as a guard for the independent
TCP file edge: that edge is chosen by the session's own DC ID (and its own
session auth key), as in FNC-Splus. This fixes the `tcp_file_dc:different_dc`
preflight refusal observed in live scanner logs; TCP success is still unverified.
