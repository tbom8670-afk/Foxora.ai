# Visual scanner pilot — Foxora.ai only

This is **off by default** in every group. A global owner, registered group
owner, or ID-registered admin of that group can send `اسکنر روشن` or
`اسکنر خاموش`. The switch is persistent per group. No bans, deletions,
strikes or outgoing cloud API requests are used by this feature.

## On the actual Android/Termux device

Install native dependencies from Termux packages, rather than Linux/glibc
Python wheels. OpenCV's Python binding is **`python-opencv-python` in the
Termux X11 repository**, NOT `python-opencv` in the main repository.
Package availability depends on the Termux mirror and device. Run these
commands in the same Termux/Python environment that runs the bot:

```sh
pkg update
pkg install python-numpy python-pillow python-onnxruntime tesseract ffmpeg
pkg install x11-repo
pkg update
pkg install python-opencv-python
python -c 'import cv2, numpy, PIL, onnxruntime; print("native imports OK")'
tesseract --list-langs
```

The language list **must contain `fas`**. If absent, obtain the official
`fas.traineddata` from `tesseract-ocr/tessdata_fast` and install it into
`$PREFIX/share/tessdata/`; check `tesseract --list-langs` again. Keep the
model file out of Git. Then install only the Python wrapper and bundled
model without replacing the Android-native ONNX/OpenCV packages:

```sh
python -m pip install --no-deps 'nudenet==3.4.2'
python -c 'from nudenet import NudeDetector; print(NudeDetector().detect)'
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
