"""Opt-in, group-scoped visual moderation PILOT for Foxora.ai only.

No strike, ban, deletion or external upload. Work never runs in the message
handler; bounded jobs are dropped rather than slowing down group commands.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from modules import admin_storage, runtime_db
from modules.group_id import normalize_group_id
from modules.group_storage import get_group_owner
from modules.owner_check import is_global_owner

ON = "اسکنر روشن"
OFF = "اسکنر خاموش"
COMMANDS = frozenset((ON, OFF))
_NAMESPACE = "visual_scanner_pilot_v1"
_ENABLED = {}
_RECENT = OrderedDict()
_NOTICE = OrderedDict()
_TASKS = set()
MAX_TASKS = 1
MAX_MEDIA_BYTES = 2 * 1024 * 1024
CACHE_SECONDS = 20 * 60
NOTICE_SECONDS = 60 * 60
MAX_CACHE = 5000
_EXPLICIT = {"FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED",
             "FEMALE_BREAST_EXPOSED", "BUTTOCKS_EXPOSED", "ANUS_EXPOSED"}
# Only test terms; configurable later, without hard-coding punitive policy.
_TEXT_TERMS = ("پورن", "سکس", "برهنه", "لخت", "porn", "xxx")
_DETECTOR = None


def _key(chat_id):
    return normalize_group_id(chat_id)


def enabled(chat_id):
    key = _key(chat_id)
    if key not in _ENABLED:
        _ENABLED[key] = bool((runtime_db.kv_get(_NAMESPACE, key) or {}).get("on"))
    return _ENABLED[key]


def _authorized(chat_id, user_id):
    if user_id is None or isinstance(user_id, bool):
        return False
    try:
        uid = int(user_id)
        if uid <= 0:
            return False
    except (TypeError, ValueError):
        return False
    if is_global_owner(uid):
        return True
    owner = get_group_owner(chat_id)
    return (owner is not None and str(owner) == str(uid)
            or admin_storage.is_admin(chat_id, uid))


def _requirements():
    missing = []
    for module in ("PIL", "numpy", "onnxruntime", "nudenet"):
        if importlib.util.find_spec(module) is None:
            missing.append(module)
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    if not shutil.which("tesseract"):
        missing.append("tesseract")
    else:
        try:
            languages = subprocess.run(
                ["tesseract", "--list-langs"], capture_output=True,
                text=True, timeout=3, check=False)
            if "fas" not in languages.stdout.split():
                missing.append("مدل فارسی Tesseract (fas)")
            if "eng" not in languages.stdout.split():
                missing.append("مدل انگلیسی Tesseract (eng)")
        except (OSError, subprocess.TimeoutExpired):
            missing.append("مدل فارسی Tesseract (fas)")
    return missing


async def command(bot, event, chat_id, user_id, text):
    if text not in COMMANDS or chat_id is None or getattr(event, "is_private", False):
        return False
    if not _authorized(chat_id, user_id):
        await event.reply("❌ فقط مالک یا ادمین ثبت‌شدهٔ همین گروه می‌تواند اسکنر را تغییر دهد.")
        return True
    key = _key(chat_id)
    if text == OFF:
        _ENABLED[key] = False
        runtime_db.kv_set(_NAMESPACE, key, {"on": False})
        await event.reply("🛑 اسکنر آزمایشی این گروه خاموش شد.")
        return True
    missing = _requirements()
    if missing:
        await event.reply("❌ اسکنر فعال نشد؛ این پیش‌نیازها روی دستگاه ربات نصب نیست: "
                          + "، ".join(missing))
        return True
    try:
        # Test native ONNX/model loading at opt-in time, not during a live
        # group message. A broken Termux wheel must not enable the scanner.
        await asyncio.wait_for(asyncio.to_thread(_detector), timeout=25)
    except Exception as exc:
        bot.logger.log_error(f"VISUAL PILOT model start failed: {type(exc).__name__}")
        await event.reply("❌ اسکنر فعال نشد؛ مدل NudeNet روی این دستگاه اجرا نشد.")
        return True
    _ENABLED[key] = True
    runtime_db.kv_set(_NAMESPACE, key, {"on": True})
    await event.reply("✅ اسکنر آزمایشی این گروه روشن شد. عکس پروفایل و "
                      "عکس/GIF پیام‌ها در پس‌زمینه بررسی می‌شوند. "
                      "فقط هشدار متنی می‌دهم؛ اخطار شمارنده‌ای یا مجازات ندارم.")
    return True


def _media_kind(message):
    """Read metadata only: unsupported media never gets downloaded."""
    doc = getattr(message, "document", None)
    mime = str(getattr(doc, "mime_type", "") or getattr(
        getattr(message, "file", None), "mime_type", "") or "").lower()
    size = getattr(doc, "size", None)
    if size is None:
        size = getattr(getattr(message, "file", None), "size", None)
    if (doc is not None or (mime and getattr(message, "photo", None) is None)) and size is None:
        return None  # no unbounded document downloads
    if size is not None:
        try:
            if int(size) > MAX_MEDIA_BYTES or int(size) < 0:
                return None
        except (TypeError, ValueError):
            return None
    if getattr(message, "photo", None) is not None or mime.startswith("image/"):
        return "image"
    # Animated GIFs in Soroush can also be video/mp4 documents.
    if getattr(message, "gif", None) is not None or mime == "video/mp4":
        return "video"
    return None


def _remember(cache, key, ttl):
    now = time.monotonic()
    until = cache.get(key, 0)
    if until > now:
        return False
    cache[key] = now + ttl
    cache.move_to_end(key)
    if len(cache) > MAX_CACHE:
        cache.popitem(last=False)
    return True


def schedule(bot, event, chat_id, user_id):
    """O(1) hot path: no await, model, network, OCR or media download."""
    if (chat_id is None or getattr(event, "is_private", False)
            or user_id is None or not enabled(chat_id) or len(_TASKS) >= MAX_TASKS
            or getattr(event, "is_edit", False)
            or getattr(event, "_is_edited_message", False)):
        return
    sender = getattr(event, "sender", None)
    if getattr(sender, "bot", False):
        return
    message = getattr(event, "message", None)
    if message is None:
        return
    group = _key(chat_id)
    photo = getattr(sender, "photo", None)
    photo_id = getattr(photo, "photo_id", None)
    # A per-user TTL covers even missing profile photos, so we do not poll
    # the Soroush server on every message or for every group this user visits.
    profile_key = ("profile", group, str(user_id), str(photo_id))
    profile = _remember(_RECENT, profile_key, CACHE_SECONDS)
    kind = _media_kind(message)
    mid = getattr(message, "id", None)
    media = bool(kind and mid is not None and _remember(
        _RECENT, ("media", group, str(mid)), CACHE_SECONDS))
    if not profile and not media:
        return
    task = asyncio.create_task(_scan(bot, event, chat_id, str(user_id),
                                     profile, kind if media else None),
                               name="pilot:visual-scan")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _detector():
    global _DETECTOR
    if _DETECTOR is None:
        from modules.nudenet_onnx_pillow import NudeDetector
        _DETECTOR = NudeDetector()  # bundled ONNX model; no cv2 needed
    return _DETECTOR


def _frames(path, kind, directory):
    from PIL import Image, ImageOps
    if kind == "video":
        if not shutil.which("ffmpeg"):
            return []
        # Take only three short, scaled samples; never decode whole videos.
        output = str(Path(directory) / "frame-%02d.jpg")
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y",
                            "-t", "8", "-i", str(path), "-vf",
                            "fps=0.4,scale=512:512:force_original_aspect_ratio=decrease",
                            "-frames:v", "3", output], timeout=12,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=False)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return sorted(str(p) for p in Path(directory).glob("frame-*.jpg"))[:3]
    try:
        with Image.open(path) as img:
            if img.width * img.height > 12_000_000:
                return []
            count = min(getattr(img, "n_frames", 1), 300)
            indexes = sorted({0, count // 2, count - 1})
            paths = []
            for index in indexes:
                img.seek(index)
                frame = ImageOps.exif_transpose(img.convert("RGB"))
                frame.thumbnail((640, 640))
                target = str(Path(directory) / f"still-{index}.jpg")
                frame.save(target, quality=80)
                paths.append(target)
            return paths
    except (OSError, ValueError):
        return []


def _analyze(path, kind):
    """CPU and OCR work in a thread, never in the asyncio message lane."""
    with tempfile.TemporaryDirectory(prefix="fox-scanner-frames-") as temp:
        frames = _frames(path, kind, temp)
        if not frames:
            return []
        findings = []
        detector = _detector()
        for frame in frames:
            for item in detector.detect(frame):
                label = str(item.get("class", ""))
                score = float(item.get("score", 0))
                if label in _EXPLICIT and score >= 0.80:
                    findings.append(("تصویر مشکوک به برهنگی", score))
            try:
                output = subprocess.run(
                    ["tesseract", frame, "stdout", "-l", "fas+eng"],
                    timeout=6, capture_output=True, text=True, check=False)
                recognized = output.stdout.casefold()
                for term in _TEXT_TERMS:
                    if term in recognized:
                        findings.append(("عبارت مشکوک در تصویر: " + term, 0))
                        break
            except (OSError, subprocess.TimeoutExpired):
                pass
        return findings


async def _scan(bot, event, group, uid, profile, kind):
    """Background I/O; warnings are advisory, group-scoped and rate-limited."""
    sender = getattr(event, "sender", None)
    label = "@" + str(getattr(sender, "username", "")).lstrip("@") if getattr(
        sender, "username", None) else "کاربر " + uid
    try:
        with tempfile.TemporaryDirectory(prefix="fox-scanner-") as temp:
            sources = []
            if profile:
                entity = sender
                if entity is None or getattr(entity, "photo", None) is None:
                    if callable(getattr(event, "get_sender", None)):
                        entity = await asyncio.wait_for(event.get_sender(), timeout=5)
                if entity is not None and getattr(entity, "photo", None) is not None:
                    try:
                        path = await asyncio.wait_for(bot.client.download_profile_photo(
                            entity, file=str(Path(temp) / "profile.jpg")), timeout=10)
                        if path and Path(path).is_file() and Path(path).stat().st_size <= MAX_MEDIA_BYTES:
                            sources.append(("عکس پروفایل", path, "image"))
                    except Exception as exc:
                        bot.logger.log_error(f"VISUAL PILOT profile download failed: {type(exc).__name__}")
            if kind:
                try:
                    downloader = (getattr(event, "download_media", None)
                                  or getattr(getattr(event, "message", None), "download_media", None))
                    if downloader is None:
                        raise RuntimeError("media download not supported by event")
                    path = await asyncio.wait_for(downloader(
                        file=str(Path(temp) / "message-media")), timeout=12)
                    if path and Path(path).is_file() and Path(path).stat().st_size <= MAX_MEDIA_BYTES:
                        sources.append(("رسانهٔ پیام", path, kind))
                except Exception as exc:
                    bot.logger.log_error(f"VISUAL PILOT media download failed: {type(exc).__name__}")
            for origin, path, media_kind in sources:
                if not enabled(group):
                    return
                try:
                    findings = await asyncio.wait_for(asyncio.to_thread(
                        _analyze, path, media_kind), timeout=30)
                except Exception as exc:
                    bot.logger.log_error(f"VISUAL PILOT inference failed: {type(exc).__name__}")
                    continue
                if findings and enabled(group) and _remember(
                        _NOTICE, (normalize_group_id(group), uid, origin), NOTICE_SECONDS):
                    score = max((value for _, value in findings), default=0)
                    reasons = "؛ ".join(dict.fromkeys(reason for reason, _ in findings))
                    detail = f" (اطمینان مدل: {score:.0%})" if score else ""
                    await bot.client.send_message(group,
                        f"⚠️ هشدار آزمایشی اسکنر: {label}\n"
                        f"منبع: {origin}\nدلیل: {reasons}{detail}\n"
                        "این نتیجه قطعی نیست و هیچ اخطار یا مجازاتی ثبت نشد.")
    except Exception as exc:
        bot.logger.log_error(f"VISUAL PILOT job failed: {type(exc).__name__}")
