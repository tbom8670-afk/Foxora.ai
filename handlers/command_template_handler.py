"""Owner-configured TEXT template for a group command.

Analogue of :mod:`handlers.command_photo_handler`, but the owner replaces the
command's **text** instead of attaching a photo. The template is stored
verbatim in the project's runtime store (``runtime_kv`` in ``bot.sqlite3``),
so it survives restarts and every group that uses the command sends exactly
that text from then on.

Commands (owner / support operator only, group chat only)::

    تنظیم قالب <دستور>      # next message from the same owner = exact template
    لغو قالب <دستور>        # remove the template of one command
    لغو تنظیم قالب          # cancel a pending registration
    قالب ها                 # list configured commands

Optional placeholders inside the template (a template **without** a
placeholder is sent exactly as written)::

    {متن}   original response text of the command
    {گروه}  group title
    {کاربر} user display name (first name / title)
    {آیدی}  numeric user id

The original command, its authorization and its handler stay untouched: only
the FIRST ``event.reply``/``respond`` (or the first ``client.send_message`` of
a bound task) is rewritten, exactly like the photo overlay.
"""
from __future__ import annotations

import contextvars
import functools
import json
import time

from modules import runtime_db
from modules.group_id import normalize_group_id
from modules.owner_check import is_global_owner
from modules import support_operator as _support_operator

NAMESPACE = "command_template_v1"
SETUP = "تنظیم قالب "
RESET = "لغو قالب "
CANCEL = "لغو تنظیم قالب"
LIST = "قالب ها"

_SESSION_TTL = 900
_MAX_TEMPLATE_CHARS = 4000
_sessions = {}  # (group, user) -> (command, monotonic)
_configured = None  # In-memory index: never hit SQLite on an ordinary command.
_config_file = None
_active_template = contextvars.ContextVar("command_template_current", default=None)

# Entity kinds we can rebuild without importing the client library at set time.
_ENTITY_FACTORY = {
    "bold": "MessageEntityBold",
    "italic": "MessageEntityItalic",
    "underline": "MessageEntityUnderline",
    "strike": "MessageEntityStrike",
    "code": "MessageEntityCode",
    "pre": "MessageEntityPre",
    "blockquote": "MessageEntityBlockquote",
}


def normalize(value):
    return " ".join(str(value or "").replace("\u200c", " ").replace("ي", "ی")
                    .replace("ك", "ک").split())


def _key(chat_id, user_id):
    return str(normalize_group_id(chat_id)), str(user_id)


def _pending(chat_id, user_id):
    key = _key(chat_id, user_id)
    item = _sessions.get(key)
    if item and time.monotonic() - item[1] > _SESSION_TTL:
        _sessions.pop(key, None)
        return None
    return item


def _config_allowed(user_id):
    """Owner or support operator may register/remove a text template."""
    return _support_operator.is_owner_or_support_operator(
        user_id, owner_check=lambda uid: is_global_owner(uid))


def is_awaiting(chat_id, user_id):
    return bool(_sessions and chat_id is not None and user_id is not None
                and _pending(chat_id, user_id) is not None
                and _config_allowed(user_id))


def warm_config():
    """Load every configured template once at startup (memory-only after)."""
    global _configured, _config_file
    db_file = str(runtime_db.DB_FILE)
    if _configured is not None and _config_file == db_file:
        return _configured
    try:
        rows = runtime_db.query_all(
            "SELECT item_key,payload FROM runtime_kv WHERE namespace=?", (NAMESPACE,))
        loaded = {}
        for command, raw in rows:
            try:
                entry = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                loaded[normalize(command)] = entry
    except Exception:
        return {}
    _configured, _config_file = loaded, db_file
    return loaded


def template_for(command):
    return warm_config().get(normalize(command))


def has_template(command):
    """Cheap boolean for dispatcher priority; never raises."""
    return template_for(command) is not None


def _entities_from_message(message):
    """Serialize available entities so the formatted template stays formatted."""
    records = []
    for entity in (getattr(message, "entities", None) or ()):
        name = type(entity).__name__.replace("MessageEntity", "").lower()
        if name not in _ENTITY_FACTORY:
            continue
        record = {"type": name,
                  "offset": int(getattr(entity, "offset", 0) or 0),
                  "length": int(getattr(entity, "length", 0) or 0)}
        if not record["length"]:
            continue
        records.append(record)
    return records or None


def _rebuild_entities(records):
    """Rebuild client entities; ``None`` means "send plain text" (never fails)."""
    if not records:
        return None
    try:
        from splusthon.tl import types as _types
    except Exception:
        return None
    built = []
    try:
        for record in records:
            factory = getattr(_types, _ENTITY_FACTORY[record["type"]])
            built.append(factory(offset=int(record["offset"]),
                                 length=int(record["length"])))
    except Exception:
        return None
    return built or None


def render(command, original_text, *, group=None, user=None, user_id=None):
    """Return ``(text, entry, substituted)`` for a command, or ``(None, None, False)``."""
    entry = template_for(command)
    if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
        return None, None, False
    text = entry["text"]
    substituted = False
    for marker, value in (("{متن}", str(original_text or "")),
                          ("{گروه}", str(group or "")),
                          ("{کاربر}", str(user or "")),
                          ("{آیدی}", "" if user_id is None else str(user_id))):
        if marker in text:
            text = text.replace(marker, value)
            substituted = True
    return text, entry, substituted


def _group_title(event):
    chat = getattr(event, "chat", None)
    for candidate in (getattr(chat, "title", None), getattr(chat, "first_name", None)):
        if candidate:
            return str(candidate)
    return ""


def _sender_name(event):
    sender = getattr(event, "sender", None)
    for candidate in (getattr(sender, "first_name", None),
                      getattr(sender, "title", None),
                      getattr(sender, "username", None)):
        if candidate:
            return str(candidate)
    return ""


# ---------------------------------------------------------------------------
# Registration flow
# ---------------------------------------------------------------------------
async def handle_setup(bot, event, chat_id, user_id, text):
    """Owner flow for «تنظیم قالب …». ``True`` means the message was consumed."""
    if chat_id is None or getattr(event, "is_private", False):
        return False
    if (getattr(event, "is_edit", False)
            or getattr(event, "_is_edited_message", False)
            or getattr(getattr(event, "message", None), "edit_date", None)):
        return False
    value = normalize(text)
    setup = value.startswith(SETUP)
    reset = value.startswith(RESET)
    cancel = value == CANCEL
    listing = value == LIST
    if not (setup or reset or cancel or listing or (user_id is not None
                                                    and _key(chat_id, user_id) in _sessions)):
        # Ordinary messages must not pay an owner lookup or a DB read.
        return False
    if user_id is None:
        sender = await event.get_sender()
        user_id = getattr(sender, "id", None)
    if user_id is None or not _config_allowed(user_id):
        return False
    key = _key(chat_id, user_id)

    if setup:
        command = value[len(SETUP):].strip()
        if len(command) < 2 or len(command) > 64 or command.startswith((SETUP, RESET)):
            await event.reply("❌ نام دستور معتبر نیست؛ مثال: تنظیم قالب فعال سازی")
            return True
        _sessions[key] = (command, time.monotonic())
        await event.reply(
            f"📝 متنِ قالبِ دستور «{command}» را در پیامِ بعدی بفرستید؛ "
            "همان متن (با همان خط‌ها و فاصله‌ها) ذخیره می‌شود.\n"
            "می‌توانید از {متن} (متنِ اصلی دستور)، {گروه}، {کاربر}، {آیدی} استفاده کنید.\n"
            "برای انصراف: لغو تنظیم قالب"
        )
        return True

    if reset:
        command = value[len(RESET):].strip()
        if not command:
            await event.reply("❌ نام دستور را بنویسید؛ مثال: لغو قالب فعال سازی")
            return True
        try:
            runtime_db.kv_delete(NAMESPACE, command)
        except Exception as error:
            bot.logger.log_error(
                f"COMMAND TEMPLATE DELETE FAILED command={command!r} error={error!r}")
            await event.reply("❌ قالب حذف نشد؛ دوباره تلاش کنید.")
            return True
        warm_config().pop(normalize(command), None)
        await event.reply(f"✅ قالب دستور «{command}» حذف شد؛ پاسخ اصلی برمی‌گردد.")
        return True

    if cancel and _pending(chat_id, user_id):
        _sessions.pop(key, None)
        await event.reply("✅ تنظیم قالب لغو شد.")
        return True

    if listing:
        templates = warm_config()
        if not templates:
            await event.reply("📝 هیچ قالبی تنظیم نشده است.")
            return True
        lines = ["📝 قالب های تنظیم شده:"]
        for command in sorted(templates)[:40]:
            preview = templates[command]["text"].replace("\n", " ").strip()
            lines.append(f"• {command} → {preview[:60]}")
        await event.reply("\n".join(lines))
        return True

    item = _pending(chat_id, user_id)
    if item is None:
        return False
    raw = getattr(getattr(event, "message", None), "message", None)
    body = raw if isinstance(raw, str) and raw.strip() else str(text or "")
    if not body.strip():
        await event.reply("❌ متن خالی است؛ متنِ قالب را بفرستید یا «لغو تنظیم قالب» بزنید.")
        return True
    if len(body) > _MAX_TEMPLATE_CHARS:
        await event.reply(f"❌ متن طولانی است (حداکثر {_MAX_TEMPLATE_CHARS} نویسه).")
        return True
    command = item[0]
    entry = {
        "text": body,  # verbatim: no normalization, no trimming of inner lines
        "entities": _entities_from_message(getattr(event, "message", None)),
        "by": user_id,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
    }
    try:
        runtime_db.kv_set(NAMESPACE, command, entry)
    except Exception as error:
        bot.logger.log_error(
            f"COMMAND TEMPLATE SAVE FAILED command={command!r} error={error!r}")
        await event.reply("❌ قالب ذخیره نشد؛ دوباره بفرستید.")
        return True
    warm_config()[normalize(command)] = entry
    _sessions.pop(key, None)
    await event.reply(f"✅ قالب دستور «{command}» ذخیره شد و از این به بعد همان متن ارسال می‌شود.")
    return True


# ---------------------------------------------------------------------------
# Sending the template instead of the handler's text
# ---------------------------------------------------------------------------
def _template_options(entry, command, original_text, event, substituted, kwargs):
    options = dict(kwargs)
    if substituted:
        # Placeholder substitution shifts offsets; never send stale entities.
        options.pop("formatting_entities", None)
        options.pop("parse_mode", None)
        return options
    entities = _rebuild_entities(entry.get("entities"))
    if entities:
        options["formatting_entities"] = entities
    else:
        options.pop("formatting_entities", None)
        options.pop("parse_mode", None)
    return options


async def send_command_template(bot, peer, command, text, entities, *,
                                parse_mode=None, group=None, user=None, user_id=None):
    """For handlers that send via ``client.send_message`` instead of ``event.reply``.

    Returns ``(sent, used_template)``; ``sent`` may be ``None`` when the client
    queues the message, so the caller gets an explicit success flag.
    """
    rendered, entry, substituted = render(
        command, text, group=group, user=user, user_id=user_id)
    if rendered is None:
        return None, False
    options = {"formatting_entities": entities, "parse_mode": parse_mode}
    if substituted:
        options = {"formatting_entities": None, "parse_mode": None}
    elif _rebuild_entities(entry.get("entities")):
        options["formatting_entities"] = _rebuild_entities(entry.get("entities"))
    try:
        sent = await bot.client.send_message(peer, rendered, **options)
        return sent, True
    except Exception as error:
        logger = getattr(bot, "logger", None)
        if logger is not None:
            try:
                logger.log_error(
                    f"COMMAND TEMPLATE SEND FAILED command={normalize(command)!r} "
                    f"error={error!r}")
            except Exception:
                pass
        return None, False


def bind_overlay(overlay):
    """Bind one configured command to its task; never a global chat setting."""
    return _active_template.set(overlay) if overlay is not None else None


def unbind_overlay(token):
    if token is not None:
        overlay = _active_template.get()
        if overlay is not None:
            overlay.closed = True
        _active_template.reset(token)


def verify_wrappers(bot):
    """Re-install the client layer if a reconnect/reinstall dropped it."""
    client = getattr(bot, "client", None)
    method = getattr(client, "send_message", None)
    alive = bool(getattr(method, "_command_template_client_wrapped", False))
    if not alive:
        alive = bool(install_client(bot))
        logger = getattr(bot, "logger", None)
        if logger is not None:
            try:
                logger.log_info(
                    "COMMAND TEMPLATE WRAP RE-INSTALLED "
                    f"configured={len(_configured or {})} alive={alive}")
            except Exception:
                pass
    return alive


def install_client(bot):
    """Catch command handlers that send through ``client.send_message`` directly.

    Inert for every other task and for commands without a template: one
    contextvar read, no disk lookup and no network request.
    """
    client = getattr(bot, "client", None)
    original = getattr(client, "send_message", None)
    if not callable(original) or getattr(original,
                                          "_command_template_client_wrapped", False):
        return False

    @functools.wraps(original)
    async def wrapped(*args, **kwargs):
        overlay = _active_template.get()
        if (overlay is not None and not overlay.used
                and not getattr(overlay, "closed", False) and len(args) <= 2):
            peer = args[0] if args else kwargs.get("entity", kwargs.get("peer"))
            text = (args[1] if len(args) > 1 else
                    kwargs.get("message", kwargs.get("text")))
            if isinstance(text, str):
                from modules.outgoing_sender import _chat_key
                if _chat_key(peer) == _chat_key(overlay.event.chat_id):
                    overlay.used = True
                    options = {key: kwargs[key] for key in (
                        "formatting_entities", "parse_mode", "buttons", "silent",
                        "schedule", "background", "reply_to") if key in kwargs}
                    rendered, entry, substituted = render(
                        overlay.command, text,
                        group=overlay.group, user=overlay.user,
                        user_id=overlay.user_id)
                    if rendered is not None:
                        options = _template_options(
                            entry, overlay.command, text, overlay.event,
                            substituted, options)
                        try:
                            sent = await original(peer, rendered, **options)
                            if sent is not None:
                                return sent
                        except Exception as error:
                            logger = getattr(bot, "logger", None)
                            if logger is not None:
                                try:
                                    logger.log_error(
                                        "COMMAND TEMPLATE SEND FAILED "
                                        f"command={normalize(overlay.command)!r} "
                                        f"error={error!r}")
                                except Exception:
                                    pass
        return await original(*args, **kwargs)

    wrapped._command_template_client_wrapped = True
    try:
        client.send_message = wrapped
    except (AttributeError, TypeError):
        return False
    return True


class FirstTemplateReply:
    """Rewrite only the first text reply of one command invocation."""

    def __init__(self, bot, event, command, entry):
        self.bot, self.event, self.command, self.entry = bot, event, command, entry
        self.used = False
        self.closed = False
        self.group = _group_title(event)
        self.user = _sender_name(event)
        self.user_id = (getattr(event, "sender_id", None)
                        or getattr(getattr(event, "sender", None), "id", None))

    async def send(self, original, args, kwargs, *, reply):
        if self.used or not args or not isinstance(args[0], str):
            return await original(*args, **kwargs)
        self.used = True
        original_text = args[0]
        rendered, entry, substituted = render(
            self.command, original_text, group=self.group, user=self.user,
            user_id=self.user_id)
        if rendered is None:
            return await original(*args, **kwargs)
        options = _template_options(entry, self.command, original_text,
                                    self.event, substituted, kwargs)
        try:
            if reply and "reply_to" not in options:
                return await original(rendered, **options)
            return await original(rendered, **options)
        except TypeError:
            # A client that does not accept formatting_entities/parse_mode.
            options.pop("formatting_entities", None)
            options.pop("parse_mode", None)
            try:
                return await original(rendered, **options)
            except Exception as error:
                self.bot.logger.log_error(
                    f"COMMAND TEMPLATE SEND FAILED command={self.command!r} "
                    f"error={error!r}")
        except Exception as error:
            self.bot.logger.log_error(
                f"COMMAND TEMPLATE SEND FAILED command={self.command!r} "
                f"error={error!r}")
        # Never swallow the command's answer: fall back to the original text.
        return await original(*args, **kwargs)


def install_on_event(bot, event, command, *, skip_if_game_active=False):
    """Wrap just this event; no global client/handler monkeypatch or access change."""
    if getattr(event, "is_private", False) or getattr(event, "_command_template_reply", None):
        return None
    entry = template_for(command)
    if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
        return None
    if skip_if_game_active:
        # Game answers/stages must never receive the opening command's text.
        from handlers.message_handler import is_game_answer_active
        actor = (getattr(event, "sender_id", None)
                 or getattr(getattr(event, "sender", None), "id", None))
        if is_game_answer_active(getattr(event, "chat_id", None), actor):
            return None
    overlay = FirstTemplateReply(bot, event, normalize(command), entry)
    try:
        for attr in ("reply", "respond"):
            original = getattr(event, attr, None)
            if not callable(original):
                continue

            async def wrapped(*args, _original=original, _reply=(attr == "reply"), **kwargs):
                return await overlay.send(_original, args, kwargs, reply=_reply)
            setattr(event, attr, wrapped)
        event._command_template_reply = overlay
    except (AttributeError, TypeError):
        return None
    return overlay


def render_for_event(command, text, event):
    """Render a stored template for a caller that sends the text itself.

    Returns ``(rendered_text, keep_entities)``; ``(None, True)`` when this
    command has no template. ``keep_entities`` is ``False`` after placeholder
    substitution, because the original entity offsets no longer match.
    """
    rendered, entry, substituted = render(
        command, text, group=_group_title(event), user=_sender_name(event),
        user_id=(getattr(event, "sender_id", None)
                 or getattr(getattr(event, "sender", None), "id", None)))
    if rendered is None:
        return None, True
    return rendered, not substituted
