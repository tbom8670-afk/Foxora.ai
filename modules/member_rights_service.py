# -*- coding: utf-8 -*-
"""📊 اختیارات یک کاربر عادی در گروه سروش‌پلاس — خواندن و نوشتنِ واقعی.

مسیرهای اثبات‌شده روی API سروش (نه حدس):

* **خواندنِ وضعیت کاربر**: ``channels.getParticipant`` →
  ``ChannelParticipantBanned.banned_rights``. برای عضو عادی/خود،
  ``ChannelParticipant``/``ChannelParticipantSelf`` برمی‌گردد که
  ``banned_rights`` ندارد (یعنی هیچ محدودیتِ شخصی روی او نیست).
* **خواندنِ پیش‌فرضِ گروه**: ``channels.getFullChannel`` →
  ``full_chat.default_banned_rights``.
* **نوشتن**: ``channels.editBanned`` با ``ChatBannedRights``؛ پرچمِ ``True``
  یعنی «مسدود» و ``False``/``None`` یعنی «محدودیتِ شخصی ندارد».
* محدودیتِ تک‌کاربره فقط برای **سوپرگروه/کانال** (``InputChannel``) وجود دارد؛
  در چتِ سادهٔ گروهی فقط اخراج و اختیاراتِ گروهی معنا دارد.
* روی ادمین/مالکِ واقعیِ سروش اعمال نمی‌شود (سرور ``UserAdminInvalid`` می‌دهد)
  و همان چیزی است که خودِ اپ هم اجازه نمی‌دهد.
* هر بار **همهٔ ۲۰ پرچم** از وضعیتِ فعلیِ سرور کپی و بعد فقط پرچم‌های
  خواسته‌شده عوض می‌شوند تا هیچ محدودیتی بی‌صدا پاک نشود.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from modules import member_rights_texts as texts
from modules.group_actions import BANNED_RIGHT_FLAGS, clone_banned_rights
from modules.manage_features import peers
from modules.manage_features.rpc import call

try:  # pragma: no cover - محیطِ بدونِ کتابخانه (تست)
    from splusthon.tl import functions, types
except ImportError:  # pragma: no cover
    functions = None
    types = None


class MemberRightsError(Exception):
    """پایهٔ خطاهای این قابلیت (پیامِ آن فارسی و قابل نمایش است)."""


class NotSupergroupError(MemberRightsError):
    pass


class TargetIsAdminError(MemberRightsError):
    pass


class TargetNotFoundError(MemberRightsError):
    pass


CREATOR_ROLES = ("creator",)
ADMIN_ROLES = ("creator", "admin")

_ROLE_BY_CLASS = {
    "ChannelParticipantCreator": "creator",
    "ChatParticipantCreator": "creator",
    "ChannelParticipantAdmin": "admin",
    "ChatParticipantAdmin": "admin",
    "ChannelParticipantBanned": "banned",
    "ChannelParticipantLeft": "left",
    "ChannelParticipant": "member",
    "ChannelParticipantSelf": "self",
    "ChatParticipant": "member",
}


def role_of(participant) -> str:
    """نقشِ واقعیِ هدف از روی شناسهٔ کلاسِ ``ChannelParticipant``."""
    if participant is None:
        return "unknown"
    return _ROLE_BY_CLASS.get(type(participant).__name__, "unknown")


def display_name(user, fallback: str = "کاربر") -> str:
    """نامِ نمایشیِ کاربر (بدون @یوزرنیم و بدون شناسهٔ عددی)."""
    if user is None:
        return fallback
    first = str(getattr(user, "first_name", "") or "").strip()
    last = str(getattr(user, "last_name", "") or "").strip()
    name = " ".join(part for part in (first, last) if part)
    if name:
        return " ".join(name.replace("\n", " ").split())
    username = str(getattr(user, "username", "") or "").strip().lstrip("@")
    return username or fallback


def user_status(user):
    """``UserStatus`` کاربر — برای خطِ «آخرین بازدید»."""
    return getattr(user, "status", None)


@dataclass
class MemberState:
    """تصویرِ لحظه‌ایِ وضعیتِ یک کاربر در گروه."""

    user_id: int | None = None
    user: object = None
    peer: object = None
    name: str = "کاربر"
    role: str = "unknown"
    rights: object = None
    group_rights: object = None
    #: مجازِ مؤثر (کاربر ∧ گروه) — همان چیزی که در پنل نمایش داده می‌شود.
    allowed: dict = field(default_factory=dict)
    #: مجازِ فردیِ کاربر (بدونِ پیش‌فرضِ گروه).
    own_allowed: dict = field(default_factory=dict)
    group_allowed: dict = field(default_factory=dict)

    @property
    def media_enabled(self) -> int:
        return texts.media_count(self.allowed)

    @property
    def is_admin(self) -> bool:
        return self.role in ADMIN_ROLES


async def resolve_channel_peer(bot, chat_id):
    """``InputPeer`` کانالِ همین گروه یا ``NotSupergroupError``."""
    peer = peers.channel_peer(bot, chat_id)
    if peer is not None and hasattr(peer, "channel_id"):
        return peer

    candidate = peers.group_peer(bot, chat_id)
    if candidate is not None and hasattr(candidate, "channel_id"):
        return peers.remember_channel_peer(bot, chat_id, candidate)

    resolver = getattr(getattr(bot, "client", None), "get_input_entity", None)
    if callable(resolver):
        for value in (candidate, -1_000_000_000_000 - int(chat_id or 0)):
            try:
                resolved = await resolver(value)
            except Exception:  # noqa: BLE001
                continue
            if resolved is not None and hasattr(resolved, "channel_id"):
                return peers.remember_channel_peer(bot, chat_id, resolved)
    raise NotSupergroupError(
        "این گروه از نوعِ سوپرگروه نیست؛ اختیارات تک‌کاربره در آن پشتیبانی نمی‌شود."
    )


async def read_participant(bot, channel_peer, user_peer, *, logger=None):
    """شرکت‌کنندهٔ هدف از سرور؛ در خطا ``None`` (یعنی «نامعلوم»).

    مسیرِ اول ``channels.getParticipant`` است. بعضی مسیرهای سروش این درخواست
    را با ``422 NOT_SUPPORTED`` رد می‌کنند؛ آن‌وقت با ``getParticipants``
    (فهرستِ اعضا) همان کاربر را پیدا می‌کنیم تا وضعیتش «ناشناخته» نماند.
    """
    if functions is None:
        return None
    request = functions.channels.GetParticipantRequest(
        channel=channel_peer, participant=user_peer
    )
    try:
        result = await call(
            lambda: bot.client(request), logger=logger,
            what="MEMBER RIGHTS GET_PARTICIPANT",
        )
        participant = getattr(result, "participant", None)
        if participant is not None:
            return participant
    except Exception as error:  # noqa: BLE001
        if logger is not None:
            logger.log_info(
                "MEMBER RIGHTS participant read failed "
                f"error={type(error).__name__} detail={error}"
            )

    wanted = peers.user_identifier(user_peer)
    if wanted is None:
        return None

    # ۲) فهرستِ کاربرانِ محدودشده: کاربرِ restricted در سروش/تلگرام با
    #    ChannelParticipantBanned و همین `banned_rights` این‌جا حاضر است.
    banned_filter = getattr(types, "ChannelParticipantsBanned", None)
    if banned_filter is not None:
        try:
            result = await call(
                lambda: bot.client(functions.channels.GetParticipantsRequest(
                    channel=channel_peer, filter=banned_filter(q=""),
                    offset=0, limit=200, hash=0)),
                logger=logger, what="MEMBER_RIGHTS GET_PARTICIPANTS_BANNED",
            )
            for member in (getattr(result, "participants", None) or ()):
                if peers.user_identifier(getattr(member, "peer", None)) == wanted \
                        or peers.user_identifier(member) == wanted:
                    return member
        except Exception as error:  # noqa: BLE001
            if logger is not None:
                logger.log_info(
                    "MEMBER RIGHTS banned-list read failed "
                    f"error={type(error).__name__} detail={error}"
                )

    # ۳) فهرستِ عمومیِ اعضا
    lister = getattr(getattr(bot, "client", None), "get_participants", None)
    if callable(lister):
        try:
            members = await lister(channel_peer, limit=200)
            for member in members:
                if peers.user_identifier(member) == wanted:
                    return getattr(member, "participant", None)
        except Exception as error:  # noqa: BLE001
            if logger is not None:
                logger.log_info(
                    "MEMBER RIGHTS participants fallback failed "
                    f"error={type(error).__name__} detail={error}"
                )
    return None


async def read_group_defaults(bot, channel_peer, *, chat_id=None, logger=None):
    """``default_banned_rights`` گروه از سه مسیر؛ در خطا ``None``.

    اگر این مقدار خوانده نشود، همهٔ ردیف‌ها «روشن» نشان داده می‌شوند و پنل
    دروغ می‌گوید؛ پس مسیرهای جایگزین هم امتحان می‌شوند:

    1. ``channels.getFullChannel`` → ``full_chat.default_banned_rights``
    2. ``channels.getChannels`` → ``channel.default_banned_rights``
    3. ``get_entity`` (کشِ خودِ کتابخانه) → ``channel.default_banned_rights``
    """
    if functions is None:
        return None

    def _from_chat(chat):
        if chat is None:
            return None
        full_chat = getattr(chat, "full_chat", None)
        if full_chat is not None:                     # messages.ChatFull
            value = getattr(full_chat, "default_banned_rights", None)
            if value is not None:
                return value
        value = getattr(chat, "default_banned_rights", None)   # channel
        if value is not None:
            return value
        return getattr(chat, "banned_rights", None)            # آخرین راه

    # ۱) getFullChannel
    try:
        result = await call(
            lambda: bot.client(functions.channels.GetFullChannelRequest(
                channel=channel_peer)),
            logger=logger, what="MEMBER_RIGHTS GET_FULL_CHANNEL",
        )
        value = _from_chat(getattr(result, "full_chat", None))
        if value is not None:
            return value
    except Exception as error:  # noqa: BLE001
        if logger is not None:
            logger.log_info(
                "MEMBER RIGHTS getFullChannel failed "
                f"error={type(error).__name__} detail={error}"
            )

    # ۲) getChannels
    try:
        result = await call(
            lambda: bot.client(functions.channels.GetChannelsRequest(
                id=[channel_peer])),
            logger=logger, what="MEMBER_RIGHTS GET_CHANNELS",
        )
        for chat in (getattr(result, "chats", None) or ()):
            value = _from_chat(chat)
            if value is not None:
                return value
    except Exception as error:  # noqa: BLE001
        if logger is not None:
            logger.log_info(
                "MEMBER RIGHTS getChannels failed "
                f"error={type(error).__name__} detail={error}"
            )

    # ۳) get_entity (احتمالاً از کش، بدون RPC)
    resolver = getattr(getattr(bot, "client", None), "get_entity", None)
    if callable(resolver):
        for target in (channel_peer, chat_id):
            if target is None:
                continue
            try:
                chat = await resolver(target)
            except Exception:  # noqa: BLE001
                continue
            value = _from_chat(chat)
            if value is not None:
                return value

    if logger is not None:
        logger.log_info("MEMBER RIGHTS group defaults unknown (all sources failed)")
    return None


async def inspect(bot, chat_id, target, *, username=None, logger=None) -> MemberState:
    """وضعیتِ کاملِ هدف برای نمایشِ پنل (نقش، حقوقِ فردی، پیش‌فرضِ گروه)."""
    channel_peer = await resolve_channel_peer(bot, chat_id)

    try:
        user, user_id = await peers.resolve_user(bot, target, chat_id=chat_id)
    except Exception as error:  # noqa: BLE001
        raise TargetNotFoundError(
            f"کاربر پیدا نشد: {getattr(error, 'message', None) or error}"
        ) from error
    if user_id is None:
        raise TargetNotFoundError("کاربر پیدا نشد.")

    if not hasattr(user, "first_name") and getattr(bot, "client", None) is not None:
        try:
            full = await bot.client.get_entity(int(user_id))
            if full is not None:
                user = full
        except Exception:  # noqa: BLE001
            pass

    participant = await read_participant(bot, channel_peer, user, logger=logger)
    rights = getattr(participant, "banned_rights", None)
    group_rights = await read_group_defaults(bot, channel_peer, chat_id=chat_id,
                                             logger=logger)

    own_allowed = texts.allowed_from_rights(rights)
    group_allowed = texts.allowed_from_rights(group_rights)

    if logger is not None:
        banned = [flag for flag in BANNED_RIGHT_FLAGS
                  if bool(getattr(rights, flag, False))] if rights is not None else []
        group_banned = [flag for flag in BANNED_RIGHT_FLAGS
                        if bool(getattr(group_rights, flag, False))] \
            if group_rights is not None else []
        logger.log_info(
            "MEMBER RIGHTS state "
            f"chat={chat_id} user={user_id} role={role_of(participant)} "
            f"participant={type(participant).__name__} "
            f"user_banned={'|'.join(banned) or '-'} "
            f"group_banned={'|'.join(group_banned) or '-'}"
        )

    return MemberState(
        user_id=int(user_id),
        user=user,
        peer=user,
        name=display_name(user, fallback=(f"@{username}" if username else "کاربر")),
        role=role_of(participant),
        rights=rights,
        group_rights=group_rights,
        allowed=texts.effective_allowed(own_allowed, group_allowed),
        own_allowed=own_allowed,
        group_allowed=group_allowed,
    )


def _known_flags(changes) -> dict:
    return {
        flag: bool(value)
        for flag, value in dict(changes or {}).items()
        if flag in BANNED_RIGHT_FLAGS
    }


async def apply_user_flags(bot, chat_id, target, changes, *, until_date=None,
                           logger=None) -> dict:
    """اعمالِ محدودیت‌ها روی یک کاربر و بازخوانیِ تأییدیِ نتیجه.

    ``changes``: ``{flag: True}`` = مسدود شود، ``{flag: False}`` = آزاد شود.
    خروجی: ``{"ok": bool, "rights": ..., "state": MemberState, "mismatch": [...]}``
    """
    if functions is None:
        raise MemberRightsError("کتابخانهٔ splusthon در دسترس نیست.")

    channel_peer = await resolve_channel_peer(bot, chat_id)
    user, user_id = await peers.resolve_user(bot, target, chat_id=chat_id)
    if user_id is None:
        raise TargetNotFoundError("کاربر پیدا نشد.")

    participant = await read_participant(bot, channel_peer, user, logger=logger)
    role = role_of(participant)
    if role in ADMIN_ROLES:
        raise TargetIsAdminError(
            "این کاربر ادمین واقعیِ گروه است؛ تغییر اختیارات روی ادمین انجام نمی‌شود."
        )

    current = getattr(participant, "banned_rights", None)
    rights = clone_banned_rights(current, **_known_flags(changes))
    try:
        rights.until_date = until_date
    except Exception:  # noqa: BLE001
        pass

    await call(
        lambda: bot.client(functions.channels.EditBannedRequest(
            channel=channel_peer, participant=user, banned_rights=rights,
        )),
        logger=logger, what="MEMBER_RIGHTS EDIT_BANNED",
    )

    verified_participant = await read_participant(
        bot, channel_peer, user, logger=logger
    )
    verified = getattr(verified_participant, "banned_rights", None)
    mismatch = [
        flag for flag, value in _known_flags(changes).items()
        if bool(getattr(verified, flag, False)) != bool(value)
    ]

    state = await inspect(bot, chat_id, user, logger=logger)
    return {
        "ok": not mismatch,
        "rights": verified,
        "state": state,
        "mismatch": mismatch,
    }


async def group_locked_flags(bot, chat_id, *, logger=None) -> dict:
    """پرچم‌هایی که در پیش‌فرضِ گروه بسته‌اند: ``{flag: True}``."""
    channel_peer = await resolve_channel_peer(bot, chat_id)
    rights = await read_group_defaults(bot, channel_peer, chat_id=chat_id,
                                       logger=logger)
    return {
        flag: True for flag in BANNED_RIGHT_FLAGS
        if bool(getattr(rights, flag, False))
    } if rights is not None else {}
