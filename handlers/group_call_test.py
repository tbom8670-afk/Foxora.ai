"""Owner-only experimental Soroush meet + audio playback.

This creates a standalone /meet/ conference, NOT a native group voice chat.
No RTC dependencies load for ordinary messages or for creating a meet link.
Audio requires an independently installed LiveKit RTC + ffmpeg binary.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
from pathlib import Path

from modules import runtime_db
from modules.group_id import normalize_group_id
from modules.owner_check import is_global_owner
from modules.runtime_paths import runtime_config_file

CREATE = "ایجاد کال"
SET_MUSIC = "تنظیم موسیقی کال"
PLAY = "پخش موسیقی"
COMMANDS = frozenset((CREATE, SET_MUSIC, PLAY))
CALLS_NS = "experimental_group_call_v1"
MUSIC_NS = "experimental_group_call_music_v1"
MUSIC_KEY = "global"
MAX_AUDIO_SIZE = 32 * 1024 * 1024
_SLUG_RE = re.compile(r"[a-zA-Z0-9-]{3,100}\Z")
_play_lock = None
_session = None
_session_group = None


def _audio_document(message):
    doc = getattr(message, "document", None)
    if doc is None:
        doc = getattr(getattr(message, "media", None), "document", None)
    mime = (getattr(doc, "mime_type", None)
            or getattr(getattr(message, "file", None), "mime_type", None)
            or "")
    return doc if doc is not None and mime.lower().startswith("audio/") else None


def _conference(obj):
    """Unwrap optional conference wrapper returned by Soroush TL."""
    value = getattr(obj, "conference", obj)
    return getattr(value, "conference", value)


async def _reply(bot, event, text):
    # The admin dispatcher queues event.reply and returns None; the message
    # should still be sent promptly without holding a media task hostage.
    await event.reply(text)


async def _create(bot, event, chat_id):
    from splusthon.tl import functions
    try:
        result = await bot.client(functions.conference.CreateConferenceCallRequest(
            version="1.0.0", name="Foxora test call"))
        slug = str(getattr(result, "slug", "") or "")
        if not _SLUG_RE.fullmatch(slug):
            raise RuntimeError("server returned no usable meet slug")
    except Exception as exc:
        bot.logger.log_error(f"EXPERIMENTAL CALL CREATE FAILED chat={chat_id} error={exc!r}")
        await _reply(bot, event, "❌ سرور سروش کال آزمایشی را ایجاد نکرد.")
        return
    # A new call in the same group replaces the *local* target; do not end a
    # previously shared meet link for participants who are still in it.
    runtime_db.kv_set(CALLS_NS, normalize_group_id(chat_id), {"slug": slug})
    await _reply(bot, event, f"🔊 لینک کال آزمایشی:\nhttps://splus.ir/meet/{slug}")


async def _set_music(bot, event):
    message = await event.get_reply_message()
    document = _audio_document(message)
    if document is None:
        await _reply(bot, event, "❌ روی فایل صوتی یا آهنگ ریپلای کنید و «تنظیم موسیقی کال» بنویسید.")
        return
    size = getattr(document, "size", None)
    if isinstance(size, int) and size > MAX_AUDIO_SIZE:
        await _reply(bot, event, "❌ حجم فایل صوتی برای تست بیشتر از ۳۲ مگابایت است.")
        return
    if size == 0:
        await _reply(bot, event, "❌ فایل صوتی خالی است.")
        return
    # Copy to this account's Saved Messages, so deletion of the group post
    # does not break future playback. A failed archive MUST NOT replace the
    # previous song with an unstable source.
    from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
    token = DISPATCH_ACTIVE_VAR.set(False)
    try:
        copy = await bot.client.send_file("me", getattr(message, "media", None) or document)
        mid = getattr(copy, "id", None)
        if not isinstance(mid, int) or mid <= 0:
            raise RuntimeError("archive returned no message id")
        runtime_db.kv_set(MUSIC_NS, MUSIC_KEY,
                          {"chat_id": "me", "message_id": mid})
    except Exception as exc:
        bot.logger.log_error(f"EXPERIMENTAL CALL MUSIC SAVE FAILED error={exc!r}")
        await _reply(bot, event, "❌ موسیقی در پیام‌های ذخیره‌شدهٔ ربات ثبت نشد.")
        return
    finally:
        DISPATCH_ACTIVE_VAR.reset(token)
    await _reply(bot, event, "✅ موسیقی کال ثبت شد.")


async def _join(bot, slug):
    from splusthon import types
    from splusthon.tl import functions
    result = await bot.client(functions.conference.ResolveConferenceCallRequest(slug=slug))
    conf = _conference(result)
    cid, access_hash = getattr(conf, "id", None), getattr(conf, "access_hash", None)
    if cid is None or access_hash is None:
        raise RuntimeError("conference could not be resolved")
    input_call = types.InputConferenceCall(id=cid, access_hash=access_hash)
    joined = await bot.client(functions.conference.JoinConferenceCallRequest(
        version="1.0.0", conference=input_call))
    connection = next((update for update in (getattr(joined, "updates", None) or ())
                       if isinstance(update, types.UpdateConferenceCallConnection)), None)
    if not connection or not getattr(connection, "url", None) or not getattr(connection, "token", None):
        raise RuntimeError("conference join returned no LiveKit url/token")
    return input_call, connection.url, connection.token


async def _play(bot, event, chat_id):
    global _play_lock, _session, _session_group
    state = runtime_db.kv_get(CALLS_NS, normalize_group_id(chat_id)) or {}
    source = runtime_db.kv_get(MUSIC_NS, MUSIC_KEY) or {}
    if not _SLUG_RE.fullmatch(str(state.get("slug", ""))):
        await _reply(bot, event, "❌ اول «ایجاد کال» را در همین گروه اجرا کنید.")
        return
    if source.get("chat_id") != "me" or not source.get("message_id"):
        await _reply(bot, event, "❌ اول با ریپلای روی آهنگ «تنظیم موسیقی کال» را اجرا کنید.")
        return
    if shutil.which("ffmpeg") is None:
        await _reply(bot, event, "❌ پخش انجام نشد؛ ffmpeg روی دستگاه ربات نصب نیست.")
        return
    try:
        from spluslib.call_audio import CallAudioSession
    except (ImportError, OSError) as exc:
        bot.logger.log_error(f"EXPERIMENTAL CALL RTC UNAVAILABLE error={exc!r}")
        await _reply(bot, event, "❌ پخش انجام نشد؛ موتور صوتی LiveKit روی دستگاه ربات در دسترس نیست.")
        return
    if _play_lock is None:
        _play_lock = asyncio.Lock()
    async with _play_lock:
        tmpdir = None
        input_call = None
        session = None
        try:
            stored = await bot.client.get_messages("me", ids=int(source["message_id"]))
            if _audio_document(stored) is None:
                raise RuntimeError("archived audio is missing")
            tmpdir = tempfile.mkdtemp(prefix="call_audio_", dir=str(
                runtime_config_file("call_audio.tmp", migrate=False).parent))
            path = await bot.client.download_media(stored, file=str(Path(tmpdir) / "music.mp3"))
            path = Path(path) if path else None
            if path is None or not path.is_file() or not (0 < path.stat().st_size <= MAX_AUDIO_SIZE):
                raise RuntimeError("downloaded audio is missing or too large")
            if _session is not None:
                await _session.disconnect()
                _session = None
                _session_group = None
            input_call, url, token = await _join(bot, state["slug"])
            session = CallAudioSession()
            await session.connect(url, token)
            await session.play(str(path))
            # play() starts a task; detect immediate decoder/RTC failures
            # instead of falsely claiming a finished or broken stream.
            await asyncio.sleep(0.15)
            task = getattr(session, "_play_task", None)
            if task is None or task.done():
                if task is not None:
                    await task  # propagate a decoder failure
                raise RuntimeError("audio stream stopped before playback began")
            task.add_done_callback(lambda _t, d=tmpdir: shutil.rmtree(d, ignore_errors=True))
            tmpdir = None
            _session, _session_group = session, normalize_group_id(chat_id)
        except Exception as exc:
            bot.logger.log_error(f"EXPERIMENTAL CALL PLAY FAILED chat={chat_id} error={exc!r}")
            if session is not None:
                try:
                    await session.disconnect()
                except Exception:
                    pass
            if input_call is not None:
                try:
                    from splusthon.tl import functions
                    await bot.client(functions.conference.LeaveConferenceCallRequest(
                        conference=input_call))
                except Exception:
                    pass
            await _reply(bot, event, "❌ پخش موسیقی در کال انجام نشد؛ خطای اتصال یا رسانه.")
        else:
            # We report a started audio track, never claim that someone heard it.
            await _reply(bot, event, "▶️ پخش موسیقی داخل کال آغاز شد.")
        finally:
            if tmpdir is not None:
                shutil.rmtree(tmpdir, ignore_errors=True)


async def handle(bot, event, chat_id, user_id, text):
    if text not in COMMANDS or chat_id is None or getattr(event, "is_private", False):
        return False
    if (getattr(event, "is_edit", False)
            or getattr(event, "_is_edited_message", False)
            or getattr(getattr(event, "message", None), "edit_date", None)):
        return False
    if user_id is None or not is_global_owner(user_id):
        await _reply(bot, event, "❌ این دستور آزمایشی فقط برای مالک سراسری است.")
        return True
    if text == CREATE:
        await _create(bot, event, chat_id)
    elif text == SET_MUSIC:
        await _set_music(bot, event)
    else:
        await _play(bot, event, chat_id)
    return True
