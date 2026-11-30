# Visual scanner pilot — Foxora.ai only

This is **off by default** in every group. A global owner, registered group
owner, or ID-registered admin of that group can send `اسکنر روشن` or
`اسکنر خاموش`. The switch is persistent per group. No bans, deletions,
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

Background jobs are limited to one total, without an unbounded queue. If
the worker is busy, newer scans are **skipped**. Up to 2 MiB of each message's
photo/GIF/MP4 metadata is accepted, with a 12-megapixel decoded still limit.
Three frames maximum are sampled from GIFs (Pillow) or short videos
(FFmpeg); no complete-video verdict is implied. The current profile photo
is checked only if SPlusthon returns a downloadable photo to this bot;
profile video/animation is NOT implemented. Per-group/user/profile checks
are cached 20 minutes; a particular user/source warning is rate-limited to
once per hour. Missing OCR/model/media or server access => no punishment.

Output scores mean model *confidence for an explicit body-part detection*,
not percentage of nakedness. Text checks are a small pilot term list, not a
comprehensive Persian moderation policy. False positives/negatives are
expected. Inspect results manually before expanding this to enforcement.
