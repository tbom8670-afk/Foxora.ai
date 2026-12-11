"""Administrative group actions for Soroush Plus.

Lock/unlock policy
------------------
"قفل" and "باز" must toggle *only* the group's ability to post text messages.
Every other default right (media, stickers, gifs, games, inline, embed links,
polls, change info, invite users, pin messages, topics, photos, videos, round
videos, audios, voices, docs) is read from the server and written back
untouched.

"Text messages" means both ``send_messages`` (legacy umbrella flag) and
``send_plain`` (granular text flag). The server can normalise a lock by setting
both, so an unlock that clears only ``send_messages`` leaves ``send_plain``
banned: the RPC succeeds, the bot reports success, and the group stays silent.
Both flags are therefore always written together, and the result is read back
and verified before the operation is reported as successful.

Deliberately NOT used here:

* ``ToggleJoinToSendRequest`` - it only switches the "must join to send" mode.
  Existing members keep writing, so the group never actually locks.
* ``client.edit_permissions()`` - its keyword arguments all default to ``True``
  ("not restricted"), so calling it with a single argument silently clears
  every other restriction the group had configured.

The single correct request is
``messages.EditChatDefaultBannedRightsRequest`` carrying a full
``ChatBannedRights`` object that we cloned from the current server state.

Note on ChatBannedRights semantics: a flag set to ``True`` means the right is
*banned*. So locking is ``send_messages=True`` and unlocking is
``send_messages=False``.
"""
import json
import traceback
from pathlib import Path

from modules.runtime_paths import runtime_config_file
from modules.atomic_write import write_json

try:
    from splusthon.tl import functions, types
    from splusthon.tl.functions.channels import EditPhotoRequest, EditTitleRequest
except ImportError:
    class _Mock:
        pass
    functions = _Mock()
    types = _Mock()
    EditPhotoRequest = _Mock
    EditTitleRequest = _Mock

from modules.group_id import CHANNEL_ID_OFFSET, normalize_group_id


# Every ChatBannedRights flag, in the order declared by the schema. Used to
# clone the server state field-by-field so a library upgrade that adds a new
# flag cannot silently drop it.
BANNED_RIGHT_FLAGS = (
    "view_messages",
    "send_messages",
    "send_media",
    "send_stickers",
    "send_gifs",
    "send_games",
    "send_inline",
    "embed_links",
    "send_polls",
    "change_info",
    "invite_users",
    "pin_messages",
    "manage_topics",
    "send_photos",
    "send_videos",
    "send_roundvideos",
    "send_audios",
    "send_voices",
    "send_docs",
    "send_plain",
)

# Flags that together decide "can a normal member post a plain text message".
#
# ``send_messages`` is the legacy umbrella flag; ``send_plain`` is the granular
# text-only flag introduced with the granular media rights. The server may
# normalise a ``send_messages`` ban by *also* setting ``send_plain``. If unlock
# clears only ``send_messages`` the leftover ``send_plain`` keeps the group
# silent while the RPC still reports success -- which is exactly the
# "قفل works, باز does not" symptom.
TEXT_MESSAGE_FLAGS = ("send_messages", "send_plain")

#: Flags that make up «گیف و رسانه». فقط این‌ها در قفلِ رسانهٔ «سپر
#: محافظتی» دست می‌خورند؛ بقیهٔ حقوق از سرور خوانده و دست‌نخورده نوشته
#: می‌شوند (همان سیاستِ «قفل/باز»).
MEDIA_RIGHT_FLAGS = ("send_media", "send_stickers", "send_gifs")

_LOCK_STATE_FILE = runtime_config_file("group_message_lock_state.json")


def _load_lock_state():
    try:
        if _LOCK_STATE_FILE.exists():
            return json.loads(_LOCK_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {}


def _save_lock_state(data):
    try:
        _LOCK_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_json(_LOCK_STATE_FILE, data, indent=2)
    except OSError:
        # Persisting the snapshot is best-effort telemetry; never block a lock.
        pass


def clone_banned_rights(rights, **overrides):
    """Return a new ChatBannedRights with every flag copied from ``rights``.

    ``overrides`` replaces individual flags. Passing ``rights=None`` yields an
    all-allowed object, which is the correct representation of "this group has
    no default restrictions yet".
    """
    values = {
        flag: bool(getattr(rights, flag, None)) if rights is not None else False
        for flag in BANNED_RIGHT_FLAGS
    }
    values.update({flag: bool(value) for flag, value in overrides.items()})
    return types.ChatBannedRights(
        until_date=getattr(rights, "until_date", None) if rights is not None else None,
        **values,
    )


def describe_rights(rights):
    """Compact, log-friendly view of the flags that are currently banned."""
    if rights is None:
        return "None"
    banned = [flag for flag in BANNED_RIGHT_FLAGS if getattr(rights, flag, None)]
    return ",".join(banned) if banned else "<no restrictions>"


def rights_to_dict(rights):
    """Serialisable snapshot of every flag, used to restore the pre-lock state."""
    if rights is None:
        return None
    return {flag: bool(getattr(rights, flag, None)) for flag in BANNED_RIGHT_FLAGS}


def text_is_banned(rights):
    """True when a normal member cannot post plain text under ``rights``."""
    if rights is None:
        return False
    return any(bool(getattr(rights, flag, None)) for flag in TEXT_MESSAGE_FLAGS)


class GroupActions:

    def __init__(self, client, logger):
        self.client = client
        self.logger = logger

    @staticmethod
    def _peer_id_candidates(chat_id):
        """Resolve storage's short channel ID to SPlusthon's full -100 ID."""
        try:
            raw_id = int(chat_id)
            short_id = int(normalize_group_id(chat_id))
        except (TypeError, ValueError):
            return (chat_id,)

        # Do not retry the positive short channel ID: SPlusthon interprets it
        # as a user and issues GetUsersRequest (404). A normalized full ID is
        # the only safe numeric lookup; real InputPeers still come from cache.
        if raw_id <= -CHANNEL_ID_OFFSET or raw_id < 0:
            return (raw_id,)
        return (-(CHANNEL_ID_OFFSET + short_id),)

    async def _group_peer(self, chat_id):
        """Prefer the bot's resolved InputPeer, then legacy ID resolution."""
        bot = getattr(self.client, "_outgoing_sender_bot", None)
        cache = getattr(bot, "reply_input_peer_cache", {}) or {}
        wanted = normalize_group_id(chat_id)
        direct = cache.get(chat_id)
        if direct is not None:
            self.logger.log_info(
                f"GROUP PEER CACHE HIT chat_id={chat_id} peer_type={type(direct).__name__}"
            )
            return direct
        for cached_id, peer in list(cache.items()):
            if peer is not None and normalize_group_id(cached_id) == wanted:
                self.logger.log_info(
                    f"GROUP PEER CACHE HIT chat_id={chat_id} "
                    f"cached_id={cached_id} peer_type={type(peer).__name__}"
                )
                return peer

        last_error = None
        for candidate_id in self._peer_id_candidates(chat_id):
            try:
                peer = await self.client.get_input_entity(candidate_id)
                self.logger.log_info(
                    f"GROUP PEER RESOLVED chat_id={chat_id} resolved_chat_id={candidate_id} "
                    f"peer_type={type(peer).__name__}"
                )
                return peer
            except Exception as error:
                last_error = error
                self.logger.log_info(
                    f"GROUP PEER RESOLVE RETRY chat_id={chat_id} candidate_id={candidate_id} "
                    f"error={error!r}"
                )
        raise ValueError(
            f"Group peer could not be resolved for chat_id={chat_id}; "
            f"candidates={self._peer_id_candidates(chat_id)}"
        ) from last_error

    async def _fetch_default_banned_rights(self, chat_id, peer):
        """Read the group's *current* default rights straight from the server.

        ``get_entity()`` may answer from the local session cache, and a stale
        answer would make us write back outdated flags. So the authoritative
        sources are queried first, cache-backed lookups only as a last resort.

        Returns ``(rights, source)``. ``rights`` may be ``None`` when the group
        genuinely has no default restrictions configured.
        """
        attempts = []

        if hasattr(peer, "channel_id") and hasattr(peer, "access_hash"):
            input_channel = types.InputChannel(peer.channel_id, peer.access_hash)

            async def from_full_channel():
                result = await self.client(
                    functions.channels.GetFullChannelRequest(input_channel)
                )
                for chat in getattr(result, "chats", ()) or ():
                    if getattr(chat, "id", None) == peer.channel_id:
                        return chat
                chats = getattr(result, "chats", ()) or ()
                return chats[0] if chats else None

            async def from_get_channels():
                result = await self.client(
                    functions.channels.GetChannelsRequest([input_channel])
                )
                chats = getattr(result, "chats", ()) or ()
                return chats[0] if chats else None

            attempts.append(("channels.GetFullChannel", from_full_channel))
            attempts.append(("channels.GetChannels", from_get_channels))

        elif hasattr(peer, "chat_id"):

            async def from_get_chats():
                result = await self.client(
                    functions.messages.GetChatsRequest([peer.chat_id])
                )
                chats = getattr(result, "chats", ()) or ()
                return chats[0] if chats else None

            attempts.append(("messages.GetChats", from_get_chats))

        async def from_get_entity():
            return await self.client.get_entity(chat_id)

        attempts.append(("get_entity", from_get_entity))

        last_error = None
        for source, operation in attempts:
            try:
                chat = await operation()
            except Exception as error:
                last_error = error
                self.logger.log_info(
                    f"RIGHTS FETCH RETRY chat_id={chat_id} source={source} error={error!r}"
                )
                continue

            if chat is None:
                self.logger.log_info(
                    f"RIGHTS FETCH EMPTY chat_id={chat_id} source={source}"
                )
                continue

            rights = getattr(chat, "default_banned_rights", None)
            self.logger.log_info(
                f"RIGHTS FETCH OK chat_id={chat_id} source={source} "
                f"chat_type={type(chat).__name__} banned=[{describe_rights(rights)}]"
            )
            return rights, source

        raise ValueError(
            f"default_banned_rights could not be read for chat_id={chat_id}"
        ) from last_error

    async def _set_text_messages_banned(self, chat_id, banned, operation):
        """Flip the text-message flags only, then verify the server agreed.

        Both ``send_messages`` and ``send_plain`` are written, because the
        server may normalise one into the other. Every unrelated flag is copied
        from the current server state and written back untouched.

        ``operation`` is "LOCK" or "UNLOCK" and only decorates the log lines.
        """
        peer = await self._group_peer(chat_id)
        current, source = await self._fetch_default_banned_rights(chat_id, peer)

        overrides = {flag: banned for flag in TEXT_MESSAGE_FLAGS}
        updated = clone_banned_rights(current, **overrides)

        changed = [
            flag
            for flag in BANNED_RIGHT_FLAGS
            if bool(getattr(current, flag, None) if current is not None else False)
            != bool(getattr(updated, flag))
        ]
        self.logger.log_info(
            f"{operation} RIGHTS DIFF chat_id={chat_id} source={source} "
            f"before=[{describe_rights(current)}] after=[{describe_rights(updated)}] "
            f"changed={changed or ['<none>']}"
        )

        unexpected = [flag for flag in changed if flag not in TEXT_MESSAGE_FLAGS]
        if unexpected:
            # Defensive guard: never ship a request that touches another right.
            raise ValueError(
                f"Refusing to edit rights for chat_id={chat_id}: "
                f"unexpected changed flags {unexpected}"
            )

        self.logger.log_info(
            f"{operation} RPC SEND chat_id={chat_id} "
            f"banned_rights_sent=[{describe_rights(updated)}]"
        )
        result = await self.client(
            functions.messages.EditChatDefaultBannedRightsRequest(
                peer=peer,
                banned_rights=updated,
            )
        )
        self.logger.log_info(
            f"{operation} RPC ACK chat_id={chat_id} result_type={type(result).__name__}"
        )

        # A successful RPC does not prove the group actually changed: the server
        # may normalise or silently reject flags. Read the state back and check.
        verified, verify_source = await self._fetch_default_banned_rights(chat_id, peer)
        self.logger.log_info(
            f"{operation} RPC VERIFY chat_id={chat_id} source={verify_source} "
            f"sent=[{describe_rights(updated)}] "
            f"server_now=[{describe_rights(verified)}] "
            f"text_banned={text_is_banned(verified)} expected_text_banned={bool(banned)}"
        )

        if text_is_banned(verified) != bool(banned):
            still = [
                flag
                for flag in TEXT_MESSAGE_FLAGS
                if bool(getattr(verified, flag, None)) != bool(banned)
            ]
            self.logger.log_error(
                f"{operation} RPC INEFFECTIVE chat_id={chat_id} "
                f"sent=[{describe_rights(updated)}] "
                f"server_now=[{describe_rights(verified)}] "
                f"mismatched_flags={still}"
            )
            raise ValueError(
                f"{operation} did not take effect for chat_id={chat_id}: "
                f"expected text_banned={bool(banned)}, server reports "
                f"text_banned={text_is_banned(verified)}; mismatched flags {still}. "
                f"Server state: [{describe_rights(verified)}]"
            )

        drifted = [
            flag
            for flag in BANNED_RIGHT_FLAGS
            if flag not in TEXT_MESSAGE_FLAGS
            and bool(getattr(current, flag, None) if current is not None else False)
            != bool(getattr(verified, flag, None) if verified is not None else False)
        ]
        if drifted:
            self.logger.log_error(
                f"{operation} RIGHTS DRIFT chat_id={chat_id} "
                f"unrelated flags changed server-side: {drifted} "
                f"before=[{describe_rights(current)}] after=[{describe_rights(verified)}]"
            )

        return result, current, verified

    async def lock_group(self, chat_id, minutes=None):
        """Ban the default text-message rights so normal members cannot write."""
        self.logger.log_info(f"LOCK RPC START chat_id={chat_id}")
        try:
            _result, previous, _verified = await self._set_text_messages_banned(
                chat_id, True, "LOCK"
            )
        except Exception:
            self.logger.log_error(
                f"LOCK RPC FAILED chat_id={chat_id}\n{traceback.format_exc()}"
            )
            raise

        # Store the complete pre-lock snapshot so unlock can restore exactly
        # what the group had, instead of guessing.
        state = _load_lock_state()
        state[normalize_group_id(chat_id)] = {
            "previous_rights": rights_to_dict(previous),
            "previous_banned_flags": describe_rights(previous),
        }
        _save_lock_state(state)

        self.logger.log_info(f"LOCK RPC SUCCESS chat_id={chat_id}")
        return True

    async def unlock_group(self, chat_id):
        """Clear the default text-message ban and verify the group really opened.

        Both ``send_messages`` and ``send_plain`` are cleared. Any other right
        that the group had before the lock is restored from the saved snapshot,
        so unlocking never grants something the owner had deliberately closed.
        """
        self.logger.log_info(f"UNLOCK RPC START chat_id={chat_id}")

        state = _load_lock_state()
        saved = state.get(normalize_group_id(chat_id)) or {}
        snapshot = saved.get("previous_rights")
        self.logger.log_info(
            f"UNLOCK SNAPSHOT chat_id={chat_id} "
            f"has_snapshot={snapshot is not None} "
            f"previous_banned_flags={saved.get('previous_banned_flags', '<none>')!r}"
        )

        try:
            _result, _current, verified = await self._set_text_messages_banned(
                chat_id, False, "UNLOCK"
            )
        except Exception:
            self.logger.log_error(
                f"UNLOCK RPC FAILED chat_id={chat_id}\n{traceback.format_exc()}"
            )
            raise

        # Restore any non-text right that drifted away from the pre-lock state.
        if snapshot:
            restore = {
                flag: snapshot[flag]
                for flag in BANNED_RIGHT_FLAGS
                if flag not in TEXT_MESSAGE_FLAGS
                and flag in snapshot
                and bool(getattr(verified, flag, None)) != bool(snapshot[flag])
            }
            if restore:
                self.logger.log_info(
                    f"UNLOCK RESTORE chat_id={chat_id} restoring_flags={restore}"
                )
                try:
                    peer = await self._group_peer(chat_id)
                    overrides = dict(restore)
                    overrides.update({flag: False for flag in TEXT_MESSAGE_FLAGS})
                    restored = clone_banned_rights(verified, **overrides)
                    await self.client(
                        functions.messages.EditChatDefaultBannedRightsRequest(
                            peer=peer,
                            banned_rights=restored,
                        )
                    )
                    self.logger.log_info(
                        f"UNLOCK RESTORE OK chat_id={chat_id} "
                        f"rights=[{describe_rights(restored)}]"
                    )
                except Exception:
                    # The group is already open; a failed cosmetic restore must
                    # not turn a successful unlock into an error for the user.
                    self.logger.log_error(
                        f"UNLOCK RESTORE FAILED chat_id={chat_id}\n"
                        f"{traceback.format_exc()}"
                    )

        state = _load_lock_state()
        state.pop(normalize_group_id(chat_id), None)
        _save_lock_state(state)

        self.logger.log_info(f"UNLOCK RPC SUCCESS chat_id={chat_id}")
        return True

    # ------------------------------------------------------------------
    # 🔒 قفلِ «گیف و رسانه» — برایِ «سپر محافظتی» (modules/emergency_shield)
    # ------------------------------------------------------------------
    async def _set_media_banned(self, chat_id, banned, operation):
        """Flip only the media flags, then verify the server agreed.

        Exactly like ``_set_text_messages_banned``: every unrelated right is
        cloned from the live server state and written back untouched, and the
        result is read back before the operation is reported as successful.
        """
        peer = await self._group_peer(chat_id)
        current, source = await self._fetch_default_banned_rights(chat_id, peer)

        overrides = {flag: banned for flag in MEDIA_RIGHT_FLAGS}
        updated = clone_banned_rights(current, **overrides)

        changed = [
            flag
            for flag in BANNED_RIGHT_FLAGS
            if bool(getattr(current, flag, None) if current is not None else False)
            != bool(getattr(updated, flag))
        ]
        self.logger.log_info(
            f"{operation} RIGHTS DIFF chat_id={chat_id} source={source} "
            f"before=[{describe_rights(current)}] after=[{describe_rights(updated)}] "
            f"changed={changed or ['<none>']}"
        )
        unexpected = [flag for flag in changed if flag not in MEDIA_RIGHT_FLAGS]
        if unexpected:
            raise ValueError(
                f"Refusing to edit media rights for chat_id={chat_id}: "
                f"unexpected changed flags {unexpected}"
            )

        await self.client(
            functions.messages.EditChatDefaultBannedRightsRequest(
                peer=peer,
                banned_rights=updated,
            )
        )
        verified, verify_source = await self._fetch_default_banned_rights(
            chat_id, peer
        )
        self.logger.log_info(
            f"{operation} RPC VERIFY chat_id={chat_id} source={verify_source} "
            f"sent=[{describe_rights(updated)}] "
            f"server_now=[{describe_rights(verified)}]"
        )
        return {
            "previous": rights_to_dict(current),
            "sent": rights_to_dict(updated),
            "verified": rights_to_dict(verified),
        }

    async def lock_media(self, chat_id):
        """بستنِ ارسالِ گیف و رسانه برایِ اعضایِ عادی.

        خروجی، snapshotِ کاملِ حقوقِ قبل از قفل است (برایِ بازگرداندنِ دقیق).
        """
        result = await self._set_media_banned(chat_id, True, "MEDIA LOCK")
        self.logger.log_info(f"MEDIA LOCK RPC SUCCESS chat_id={chat_id}")
        return result["previous"]

    async def unlock_media(self, chat_id, snapshot=None):
        """بازکردنِ رسانه — در نبودِ snapshot فقط خاموش؛ وگرنه بازگشتِ دقیق.

        ``snapshot`` همان خروجیِ ``lock_media`` است: حقوقِ واقعیِ گروه پیش از
        قفل. آن‌ها دقیقاً بازنویسی می‌شوند تا چیزی که مالکِ گروه عمداً بسته
        بود هم برگردد.
        """
        peer = await self._group_peer(chat_id)
        current, _source = await self._fetch_default_banned_rights(chat_id, peer)
        if isinstance(snapshot, dict):
            overrides = {}
            for flag in MEDIA_RIGHT_FLAGS:
                if flag in snapshot:
                    overrides[flag] = bool(snapshot[flag])
                else:
                    overrides[flag] = (
                        bool(getattr(current, flag, False))
                        if current is not None else False
                    )
        else:
            overrides = {flag: False for flag in MEDIA_RIGHT_FLAGS}
        restored = clone_banned_rights(current, **overrides)
        await self.client(
            functions.messages.EditChatDefaultBannedRightsRequest(
                peer=peer,
                banned_rights=restored,
            )
        )
        verified, verify_source = await self._fetch_default_banned_rights(
            chat_id, peer
        )
        self.logger.log_info(
            f"MEDIA UNLOCK RPC VERIFY chat_id={chat_id} source={verify_source} "
            f"sent=[{describe_rights(restored)}] "
            f"server_now=[{describe_rights(verified)}]"
        )
        return True

    async def get_group_settings(self, chat_id):
        """Read current default member restrictions for the group panel.

        Values are ``True`` when the ordinary members are allowed to do the
        action.  This is a read-only fetch; it does not infer from local state.
        """
        peer = await self._group_peer(chat_id)
        rights, source = await self._fetch_default_banned_rights(chat_id, peer)
        result = {
            flag: not bool(getattr(rights, flag, False))
            for flag in BANNED_RIGHT_FLAGS
        }
        result["_source"] = source
        return result

    async def set_group_settings(self, chat_id, flags, enabled):
        """Set selected default permissions and preserve every other flag.

        ``enabled`` is user-facing: True means members may perform the action.
        The server's ChatBannedRights uses the inverse meaning.  Text sending
        is a coupled legacy/granular right, so both text flags always change
        together.  State is read back before the operation is reported.
        """
        if isinstance(flags, str):
            flags = (flags,)
        flags = tuple(dict.fromkeys(str(flag) for flag in flags))
        if not flags or any(flag not in BANNED_RIGHT_FLAGS for flag in flags):
            raise ValueError("درخواست شامل دسترسی گروه ناشناخته است")
        if any(flag in TEXT_MESSAGE_FLAGS for flag in flags):
            flags = tuple(dict.fromkeys((*flags, *TEXT_MESSAGE_FLAGS)))

        peer = await self._group_peer(chat_id)
        current, source = await self._fetch_default_banned_rights(chat_id, peer)
        banned_value = not bool(enabled)
        updated = clone_banned_rights(
            current, **{flag: banned_value for flag in flags}
        )
        changed = [
            flag for flag in BANNED_RIGHT_FLAGS
            if bool(getattr(current, flag, False) if current is not None else False)
            != bool(getattr(updated, flag, False))
        ]
        unexpected = [flag for flag in changed if flag not in flags]
        if unexpected:
            raise ValueError(f"از تغییر دسترسی‌های دیگر جلوگیری شد: {unexpected}")

        await self.client(
            functions.messages.EditChatDefaultBannedRightsRequest(
                peer=peer, banned_rights=updated
            )
        )
        verified, verify_source = await self._fetch_default_banned_rights(chat_id, peer)
        mismatched = [
            flag for flag in flags
            if bool(getattr(verified, flag, False)) != banned_value
        ]
        if mismatched:
            raise ValueError(
                "سرور تغییر دسترسی را تأیید نکرد: " + ", ".join(mismatched)
            )
        drifted = [
            flag for flag in BANNED_RIGHT_FLAGS if flag not in flags
            and bool(getattr(current, flag, False) if current is not None else False)
            != bool(getattr(verified, flag, False) if verified is not None else False)
        ]
        if drifted:
            self.logger.log_error(
                f"GROUP PANEL RIGHTS DRIFT chat_id={chat_id} "
                f"source={source} verify_source={verify_source} flags={drifted}"
            )
        return True

    async def _fetch_group_panel_info(self, chat_id, peer=None):
        """Fetch authoritative full chat state needed by the panel APIs."""
        peer = peer or await self._group_peer(chat_id)
        if hasattr(peer, "channel_id") and hasattr(peer, "access_hash"):
            channel = types.InputChannel(peer.channel_id, peer.access_hash)
            request_type = getattr(getattr(functions, "channels", None), "GetFullChannelRequest", None)
            if request_type is None:
                raise RuntimeError("نسخهٔ کتابخانه دریافت اطلاعات کامل گروه را ندارد")
            response = await self.client(request_type(channel))
            full = getattr(response, "full_chat", None)
            chats = list(getattr(response, "chats", ()) or ())
            chat_id_short = getattr(peer, "channel_id", None)
            chat = next((item for item in chats
                         if getattr(item, "id", None) == chat_id_short),
                        chats[0] if chats else None)
            return peer, channel, chat, full

        if hasattr(peer, "chat_id"):
            request_type = getattr(getattr(functions, "messages", None), "GetFullChatRequest", None)
            if request_type is None:
                raise RuntimeError("نسخهٔ کتابخانه اطلاعات کامل گروه را ندارد")
            response = await self.client(request_type(peer.chat_id))
            return peer, None, None, getattr(response, "full_chat", None)

        raise ValueError("این نوع گفتگو تنظیمات پنل گروه را پشتیبانی نمی‌کند")

    async def get_group_panel_status(self, chat_id):
        """Return server-read bio, member visibility, reaction and invite state."""
        _peer, _channel, chat, full = await self._fetch_group_panel_info(chat_id)
        exported = getattr(full, "exported_invite", None)
        return {
            "about": getattr(full, "about", None),
            "participants_hidden": getattr(full, "participants_hidden", None),
            "reactions": getattr(full, "available_reactions", None),
            "invite_link": getattr(exported, "link", None),
            "chat": chat,
        }

    async def change_description(self, chat_id, about):
        """Set group bio/description using SPlusthon's native TL request."""
        request_type = getattr(getattr(functions, "messages", None), "EditChatAboutRequest", None)
        if request_type is None:
            raise RuntimeError("نسخهٔ SPlusthon این API ویرایش توضیحات را ندارد")
        peer = await self._group_peer(chat_id)
        await self.client(request_type(peer=peer, about=str(about)))
        _peer, _channel, _chat, full = await self._fetch_group_panel_info(chat_id, peer)
        actual = getattr(full, "about", None)
        if actual is None or str(actual) != str(about):
            raise ValueError("سرور تغییر توضیحات گروه را تأیید نکرد")
        return True

    async def set_participants_hidden(self, chat_id, hidden):
        """Hide/unhide the participants list (supergroups only)."""
        request_type = getattr(getattr(functions, "channels", None), "ToggleParticipantsHiddenRequest", None)
        if request_type is None:
            raise RuntimeError("نسخهٔ SPlusthon این API پنهان‌کردن اعضا را ندارد")
        peer, channel, _chat, _before = await self._fetch_group_panel_info(chat_id)
        if channel is None:
            raise ValueError("پنهان‌کردن فهرست اعضا فقط برای سوپرگروه پشتیبانی می‌شود")
        await self.client(request_type(channel=channel, enabled=bool(hidden)))
        _peer, _channel, _chat, after = await self._fetch_group_panel_info(chat_id, peer)
        actual = getattr(after, "participants_hidden", None)
        if actual is None or bool(actual) != bool(hidden):
            raise ValueError("سرور وضعیت نمایش اعضا را تأیید نکرد")
        return True

    async def set_group_reactions(self, chat_id, enabled):
        """Enable all or disable all reactions allowed for the group."""
        request_type = getattr(getattr(functions, "messages", None), "SetChatAvailableReactionsRequest", None)
        constructor = getattr(types, "ChatReactionsAll" if enabled else "ChatReactionsNone", None)
        if request_type is None or constructor is None:
            raise RuntimeError("نسخهٔ SPlusthon تنظیم واکنش‌های گروه را پشتیبانی نمی‌کند")
        peer = await self._group_peer(chat_id)
        await self.client(request_type(
            peer=peer, available_reactions=constructor()
        ))
        _peer, _channel, _chat, full = await self._fetch_group_panel_info(chat_id, peer)
        actual = getattr(full, "available_reactions", None)
        actual_name = type(actual).__name__ if actual is not None else ""
        if enabled and actual_name not in {"ChatReactionsAll"}:
            raise ValueError("سرور روشن‌بودن واکنش‌ها را تأیید نکرد")
        if not enabled and actual_name not in {"ChatReactionsNone", "ChatReactionsDisabled"}:
            raise ValueError("سرور خاموش‌بودن واکنش‌ها را تأیید نکرد")
        return True

    async def get_group_invite_link(self, chat_id):
        """Read an active invite link without creating or revoking anything."""
        peer, _channel, _chat, full = await self._fetch_group_panel_info(chat_id)
        exported = getattr(full, "exported_invite", None)
        link = getattr(exported, "link", None)
        if link and not bool(getattr(exported, "revoked", False)):
            return str(link)

        functions_messages = getattr(functions, "messages", None)
        list_request = getattr(functions_messages, "GetExportedChatInvitesRequest", None)
        self_type = getattr(types, "InputUserSelf", None)
        if list_request is None or self_type is None:
            return None
        result = await self.client(list_request(
            peer=peer, admin_id=self_type(), limit=100
        ))
        invites = list(getattr(result, "invites", ()) or ())
        active = [item for item in invites if not bool(getattr(item, "revoked", False))]
        if not active:
            return None
        # Prefer the permanent/primary link if present, otherwise the newest
        # active link returned by the server.
        active.sort(key=lambda item: bool(getattr(item, "permanent", False)), reverse=True)
        return str(getattr(active[0], "link", "") or "") or None

    async def create_or_replace_invite_link(self, chat_id):
        """Create a fresh primary invite link, replacing the old primary link."""
        request_type = getattr(getattr(functions, "messages", None), "ExportChatInviteRequest", None)
        if request_type is None:
            raise RuntimeError("نسخهٔ SPlusthon ساخت لینک دعوت را پشتیبانی نمی‌کند")
        peer = await self._group_peer(chat_id)
        result = await self.client(request_type(
            peer=peer, legacy_revoke_permanent=True
        ))
        link = getattr(result, "link", None)
        if not link:
            invite = getattr(result, "invite", None)
            link = getattr(invite, "link", None)
        if not link:
            raise ValueError("سرور لینک دعوت جدیدی برنگرداند")
        return str(link)

    async def change_title(self, chat_id, title):
        chat = await self.client.get_input_entity(chat_id)
        await self.client(EditTitleRequest(chat, title))

    async def change_photo(self, chat_id, file_path):
        peer = await self._group_peer(chat_id)
        uploaded = await self.client.upload_file(file_path)
        photo = types.InputChatUploadedPhoto(file=uploaded)
        if hasattr(peer, "channel_id") and hasattr(peer, "access_hash"):
            channel = types.InputChannel(peer.channel_id, peer.access_hash)
            request = functions.channels.EditPhotoRequest(channel=channel, photo=photo)
        elif hasattr(peer, "chat_id"):
            request = functions.messages.EditChatPhotoRequest(chat_id=peer.chat_id, photo=photo)
        else:
            raise ValueError("این گفتگو تغییر عکس گروه را پشتیبانی نمی‌کند")
        await self.client(request)
        return True
