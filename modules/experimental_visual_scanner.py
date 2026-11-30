"""Opt-in, group-scoped visual moderation PILOT for Foxora.ai only.

No strike, ban, deletion or external upload. Work never runs in the message
handler; bounded jobs are dropped rather than slowing down group commands.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict, Counter, defaultdict, deque
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from modules import admin_storage, runtime_db
from modules.group_id import normalize_group_id
from modules.group_storage import get_group_owner
from modules.owner_check import get_owner, is_global_owner

ON = "اسکنر روشن"
OFF = "اسکنر خاموش"
LOG = "لاگ اسکنر"
COMMANDS = frozenset((ON, OFF, LOG))
_NAMESPACE = "visual_scanner_pilot_v1"
_ENABLED = {}
_RECENT = OrderedDict()
_NOTICE = OrderedDict()
_TASKS = set()
_PENDING = deque()
_MAX_PENDING = 2  # two media messages behind one active worker; no unbounded queue
_STATS = defaultdict(Counter)
_HISTORY = defaultdict(lambda: deque(maxlen=24))
_LOG_SENT = {}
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


class NoFramesError(ValueError):
    """Media was fetched, but no bounded frame could be decoded."""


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


def _trace(chat_id, step, message_id=None, detail=None):
    """Bounded, text-only diagnostics; never store media or recognized text."""
    group = _key(chat_id)
    _STATS[group][step] += 1
    when = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    marker = f" پیام {message_id}" if message_id is not None else ""
    # A class name / numeric RPC code is safe to send to the owner; raw
    # exception strings can contain media URLs, session data or usernames.
    suffix = f" ({detail})" if detail else ""
    _HISTORY[group].append(f"{when}{marker} — {step}{suffix}")


def _error_code(exc):
    label = type(exc).__name__[:64]
    # These three strings originate ONLY from our own scanner_media_dc.py.
    # Never include arbitrary RPC exception text or file URLs in owner logs.
    if label == "MediaDcUnavailable":
        safe_reasons = {
            "no server config": "config_unavailable",
            "server exposes no media-only DC": "no_advertised_media_dc",
            "media sender is not connected": "media_connection_unavailable",
        }
        reason = str(exc)
        prefix = "media sender is not connected:"
        detail = reason[len(prefix):] if reason.startswith(prefix) else ""
        import re
        if reason.startswith("tcp_file_dc:"):
            tcp_reason = reason[len("tcp_file_dc:"):]
            if tcp_reason in {"unsupported_dc", "different_dc", "no_authorized_key", "primary_sender", "unknown", "TimeoutError", "ConnectionError", "OSError", "OtherError"}:
                label += ":" + reason
            else:
                label += ":unknown"
        elif re.fullmatch(r"(connect|export_auth|import_auth|setup)_(TimeoutError|ConnectionError|OSError|RPCError|AttributeError|TypeError|ValueError|RuntimeError|OtherError)(_RPC[1-5][0-9]{2})?", detail):
            label += ":media_connection_unavailable:" + detail
        else:
            label += ":" + safe_reasons.get(reason, "unknown")
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        label += f" RPC:{code}"
    return label


def _report(chat_id):
    group = _key(chat_id)
    counts = _STATS[group]
    lines = [f"🧪 لاگ اسکنر — گروه {group}",
             "وضعیت: " + ("روشن" if enabled(group) else "خاموش"),
             f"در حال پردازش: {len(_TASKS)} | در صف: {len(_PENDING)}",
             "آستانهٔ آزمایشی تشخیص برهنگی: اطمینان مدل ۶۵٪",
             f"رسانهٔ شناسایی‌شده: {counts['media_seen']}",
             f"دانلود موفق: {counts['media_downloaded']}",
             f"تحلیل انجام‌شده: {counts['analyzed']}",
             f"نتیجه بدون تطبیق: {counts['no_match']}",
             f"پروفایل دریافت‌شده/دسترس‌ناپذیر: {counts['profile_downloaded']}/{counts['profile_unavailable']}",
             f"رسانه بدون فریم قابل‌خواندن: {counts['no_frames']}",
             f"هشدار ارسال‌شده: {counts['notice_sent']}",
             f"ردشده به‌علت حجم/ابهام: {counts['media_oversize'] + counts['media_unknown_size']}",
             f"جاافتاده به‌علت شلوغی: {counts['busy_drop']}",
             f"خطای دانلود رسانه/پروفایل: {counts['download_error']}/{counts['profile_download_error']}",
             f"خطای تحلیل: {counts['inference_error']}",
             "آخرین رویدادها:"]
    lines.extend(list(_HISTORY.get(group, ())) [-14:] or ["رویدادی ثبت نشده است."])
    lines.append("گزارش فقط از زمان آخرین راه‌اندازی ربات است؛ نتیجهٔ مدل قطعی نیست.")
    return "\n".join(lines)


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
    if text == LOG:
        owner_id = get_owner().get("user_id")
        if owner_id is None:
            await event.reply("❌ مالک سراسری تنظیم نشده؛ لاگ ارسال نشد.")
            return True
        now = time.monotonic()
        if _LOG_SENT.get(key, 0) > now:
            await event.reply("⏳ لطفاً چند ثانیه بعد دوباره لاگ اسکنر را درخواست کنید.")
            return True
        try:
            await bot.client.send_message(int(owner_id), _report(chat_id))
        except Exception as exc:
            bot.logger.log_error(f"VISUAL PILOT owner DM failed: {type(exc).__name__}")
            await event.reply("❌ ارسال لاگ به پیوی مالک سراسری انجام نشد؛ مالک ابتدا پیوی ربات را باز کند.")
            return True
        _LOG_SENT[key] = now + 20
        await event.reply("✅ لاگ همین گروه به پیوی مالک سراسری فرستاده شد.")
        return True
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


def _media_details(message):
    """SPlusthon may expose photo/document at message OR message.media."""
    wrapper = getattr(message, "media", None)
    doc = (getattr(message, "document", None)
           or getattr(wrapper, "document", None))
    photo = (getattr(message, "photo", None)
             or getattr(wrapper, "photo", None))
    file = getattr(message, "file", None)
    mime = str(getattr(doc, "mime_type", "") or getattr(file, "mime_type", "") or "").lower()
    has_gif = (bool(getattr(message, "gif", None))
               or bool(getattr(message, "animation", None))
               or any("Animated" in attr.__class__.__name__
                      for attr in (getattr(doc, "attributes", None) or ())))
    if photo is None and doc is None and not mime and not has_gif:
        return None, "no_media"
    size = getattr(doc, "size", None)
    if size is None:
        size = getattr(file, "size", None)
    if photo is None and size is None:
        return None, "media_unknown_size"  # never download unbounded documents
    if size is not None:
        try:
            if int(size) > MAX_MEDIA_BYTES or int(size) < 0:
                return None, "media_oversize"
        except (TypeError, ValueError):
            return None, "media_unknown_size"
    if photo is not None or mime.startswith("image/"):
        return "image", "ok"
    if has_gif or mime.startswith("video/mp4"):
        return "video", "ok"  # GIF may be transported as video/mp4
    return None, "media_unsupported"


def _media_kind(message):
    return _media_details(message)[0]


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


def _start_worker():
    if _PENDING and not _TASKS:
        task = asyncio.create_task(_drain_jobs(), name="pilot:visual-scan")
        _TASKS.add(task)
        def finished(done):
            _TASKS.discard(done)
            _start_worker()  # a new message can arrive between last pop and callback
        task.add_done_callback(finished)


async def _drain_jobs():
    while _PENDING:
        bot, event, chat_id, uid, profile, kind = _PENDING.popleft()
        try:
            await _scan(bot, event, chat_id, uid, profile, kind)
        except Exception as exc:
            _trace(chat_id, "job_error", getattr(getattr(event, "message", None), "id", None))
            bot.logger.log_error(f"VISUAL PILOT worker failed: {type(exc).__name__}")


def schedule(bot, event, chat_id, user_id):
    """Metadata-only hot path: bounded queue; no network or inference await."""
    if (chat_id is None or getattr(event, "is_private", False)
            or user_id is None or not enabled(chat_id)
            or getattr(event, "is_edit", False)
            or getattr(event, "_is_edited_message", False)):
        return
    sender = getattr(event, "sender", None)
    if getattr(sender, "bot", False):
        return
    message = getattr(event, "message", None)
    if message is None:
        return
    mid = getattr(message, "id", None)
    kind, reason = _media_details(message)
    if reason not in ("no_media", "ok"):
        _trace(chat_id, reason, mid)
    if kind:
        _trace(chat_id, "media_seen", mid)
    group = _key(chat_id)
    photo = getattr(sender, "photo", None)
    photo_id = getattr(photo, "photo_id", None)
    profile_key = ("profile", group, str(user_id), str(photo_id))
    media_key = ("media", group, str(mid))
    profile_new = _RECENT.get(profile_key, 0) <= time.monotonic()
    media_new = bool(kind and mid is not None and
                     _RECENT.get(media_key, 0) <= time.monotonic())
    if not profile_new and not media_new:
        return
    if len(_PENDING) >= _MAX_PENDING:
        _trace(chat_id, "busy_drop", mid)
        return
    if not media_new and _TASKS:
        # Only fresh media may wait behind an active scan. A profile-only
        # check retries on this user's next message without blocking chat.
        _trace(chat_id, "busy_drop", mid)
        return
    profile = bool(profile_new and _remember(_RECENT, profile_key, CACHE_SECONDS))
    media = bool(media_new and _remember(_RECENT, media_key, CACHE_SECONDS))
    if not profile and not media:
        return
    _PENDING.append((bot, event, chat_id, str(user_id), profile,
                     kind if media else None))
    _trace(chat_id, "scheduled", mid)
    _start_worker()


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
                            "-frames:v", "5", output], timeout=12,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=False)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return sorted(str(p) for p in Path(directory).glob("frame-*.jpg"))[:5]
    try:
        with Image.open(path) as img:
            if img.width * img.height > 12_000_000:
                return []
            count = min(getattr(img, "n_frames", 1), 300)
            indexes = sorted({(count - 1) * i // min(count - 1, 4)
                              for i in range(min(count, 5))}) if count > 1 else [0]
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
            raise NoFramesError("no decodable frames")
        findings = []
        detector = _detector()
        for frame in frames:
            for item in detector.detect(frame):
                label = str(item.get("class", ""))
                score = float(item.get("score", 0))
                if label in _EXPLICIT and score >= 0.65:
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
    """Process message media FIRST; a slow profile RPC cannot starve it."""
    sender = getattr(event, "sender", None)
    label = "@" + str(getattr(sender, "username", "")).lstrip("@") if getattr(
        sender, "username", None) else "کاربر " + uid
    mid = getattr(getattr(event, "message", None), "id", None)
    try:
        with tempfile.TemporaryDirectory(prefix="fox-scanner-") as temp:
            sources = []
            if kind:
                message = event.message
                raw_media = getattr(message, "media", None)
                attempts = []
                if raw_media is not None:
                    attempts.append(("media", lambda target: bot.client.download_media(
                        raw_media, file=target)))
                attempts.append(("message", lambda target: bot.client.download_media(
                    message, file=target)))
                downloader = (getattr(message, "download_media", None)
                              or getattr(event, "download_media", None))
                if callable(downloader):
                    attempts.append(("event", lambda target: downloader(file=target)))
                errors = []
                server_422 = False
                for index, (source, download) in enumerate(attempts):
                    try:
                        # Raw SPlusthon MessageMediaPhoto/Document avoids
                        # fragile Message.input_chat / event proxy behavior.
                        path = await asyncio.wait_for(download(
                            str(Path(temp) / f"message-media-{index}")), timeout=8)
                        if (path and isinstance(path, (str, Path))
                                and Path(path).is_file()
                                and 0 < Path(path).stat().st_size <= MAX_MEDIA_BYTES):
                            sources.append(("رسانهٔ پیام", path, kind))
                            _trace(group, "media_downloaded", mid, source)
                            break
                        errors.append(f"{source}:empty")
                    except Exception as exc:
                        errors.append(f"{source}:{_error_code(exc)}")
                        if getattr(exc, "code", None) == 422:
                            server_422 = True
                            break  # all three old routes use the same main sender
                if not sources and server_422:
                    try:
                        from modules.scanner_media_dc import download as media_dc_download
                        path = await asyncio.wait_for(media_dc_download(
                            bot.client, str(Path(temp) / "media-dc-file"),
                            message=message), timeout=22)
                        if path and Path(path).is_file():
                            sources.append(("رسانهٔ پیام", path, kind))
                            _trace(group, "media_downloaded", mid,
                                   getattr(bot.client, "_scanner_media_transport", "media_only_dc"))
                    except Exception as exc:
                        errors.append(f"media_only_dc:{_error_code(exc)}")
                if not sources:
                    if errors and all(item.endswith(":empty") for item in errors):
                        _trace(group, "download_empty_or_oversize", mid,
                               ",".join(errors)[:140])
                    else:
                        _trace(group, "download_error", mid,
                               ",".join(errors)[:140] or "no downloader")
                    bot.logger.log_error(
                        f"VISUAL PILOT media download failed chat={_key(group)} "
                        f"mid={mid} methods={','.join(errors)[:140]}")
            # Analyze the urgent message before a potentially slow profile RPC.
            for origin, path, media_kind in sources:
                await _analyze_and_notify(bot, group, uid, label, mid,
                                          origin, path, media_kind)
            if profile and enabled(group):
                entity = sender
                if entity is None or getattr(entity, "photo", None) is None:
                    if callable(getattr(event, "get_sender", None)):
                        try:
                            entity = await asyncio.wait_for(event.get_sender(), timeout=5)
                        except Exception as exc:
                            _trace(group, "profile_fetch_error", mid, _error_code(exc))
                            bot.logger.log_error(f"VISUAL PILOT get_sender failed: {type(exc).__name__}")
                if entity is not None and getattr(entity, "photo", None) is not None:
                    downloaded = False
                    errors = []
                    for source in ("sender", "fresh_entity"):
                        if source == "fresh_entity":
                            try:
                                entity = await asyncio.wait_for(
                                    bot.client.get_entity(int(uid)), timeout=6)
                            except Exception as exc:
                                errors.append(f"{source}:{_error_code(exc)}")
                                break
                            if entity is None or getattr(entity, "photo", None) is None:
                                errors.append(f"{source}:no_photo")
                                break
                        try:
                            path = await asyncio.wait_for(
                                bot.client.download_profile_photo(
                                    entity, file=str(Path(temp) / f"profile-{source}.jpg")),
                                timeout=8)
                            if (path and isinstance(path, (str, Path))
                                    and Path(path).is_file()
                                    and 0 < Path(path).stat().st_size <= MAX_MEDIA_BYTES):
                                _trace(group, "profile_downloaded", mid, source)
                                await _analyze_and_notify(bot, group, uid, label, mid,
                                                          "عکس پروفایل", path, "image")
                                downloaded = True
                                break
                            errors.append(f"{source}:empty")
                        except Exception as exc:
                            errors.append(f"{source}:{_error_code(exc)}")
                    if not downloaded and any("RPC:422" in item for item in errors):
                        try:
                            from modules.scanner_media_dc import download as media_dc_download
                            path = await asyncio.wait_for(media_dc_download(
                                bot.client, str(Path(temp) / "media-dc-profile.jpg"),
                                entity=entity), timeout=22)
                            if path and Path(path).is_file():
                                _trace(group, "profile_downloaded", mid,
                                       getattr(bot.client, "_scanner_media_transport", "media_only_dc"))
                                await _analyze_and_notify(bot, group, uid, label, mid,
                                                          "عکس پروفایل", path, "image")
                                downloaded = True
                        except Exception as exc:
                            errors.append(f"media_only_dc:{_error_code(exc)}")
                    if not downloaded:
                        _trace(group, "profile_download_error", mid,
                               ",".join(errors)[:140])
                        bot.logger.log_error(
                            f"VISUAL PILOT profile download failed chat={_key(group)} "
                            f"mid={mid} methods={','.join(errors)[:140]}")
                else:
                    _trace(group, "profile_unavailable", mid)
    except Exception as exc:
        _trace(group, "job_error", mid, _error_code(exc))
        bot.logger.log_error(f"VISUAL PILOT job failed: {type(exc).__name__}")


async def _analyze_and_notify(bot, group, uid, label, mid, origin, path, kind):
    if not enabled(group):
        return
    try:
        findings = await asyncio.wait_for(asyncio.to_thread(
            _analyze, path, kind), timeout=30)
    except NoFramesError:
        _trace(group, "no_frames", mid)
        return
    except Exception as exc:
        _trace(group, "inference_error", mid, _error_code(exc))
        bot.logger.log_error(f"VISUAL PILOT inference failed: {type(exc).__name__}")
        return
    _trace(group, "analyzed", mid)
    if not findings:
        _trace(group, "no_match", mid)
        return
    if not enabled(group):
        return
    if not _remember(_NOTICE, (_key(group), uid, origin), NOTICE_SECONDS):
        _trace(group, "notice_cooldown", mid)
        return
    score = max((value for _, value in findings), default=0)
    reasons = "؛ ".join(dict.fromkeys(reason for reason, _ in findings))
    detail = f" (اطمینان مدل: {score:.0%})" if score else ""
    try:
        await bot.client.send_message(group,
            f"⚠️ هشدار آزمایشی اسکنر: {label}\n"
            f"منبع: {origin}\nدلیل: {reasons}{detail}\n"
            "این نتیجه قطعی نیست و هیچ اخطار یا مجازاتی ثبت نشد.")
        _trace(group, "notice_sent", mid)
    except Exception as exc:
        _trace(group, "notice_error", mid, _error_code(exc))
        bot.logger.log_error(f"VISUAL PILOT notice send failed: {type(exc).__name__}")
