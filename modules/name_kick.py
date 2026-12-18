"""Bounded, registered-admin-only display-name ban workflow (no mute mode).

Snapshot up to three sequential 100-entry server pages BEFORE any mutation:
otherwise a successful ban shifts offsets and the next page skips members.
Only one feature job per bot; writes are sequential, never a 300-item queue.
"""
from __future__ import annotations

import asyncio
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass

from splusthon.tl import functions, types
from modules.admin_storage import is_admin
from modules.group_storage import get_group_owner, is_active
from modules import support_access
from modules.admin_tools import is_global_owner
from modules.group_id import normalize_group_id
from modules.manage_features.peers import group_peer
from modules.persian_names import normalize as normalize_name
from modules.self_admin_shield import is_self_target, known_bot_id
from modules.vip_storage import is_vip

PAGE_SIZE = 100
READ_TIMEOUT = 10.0
PAGE_DELAY = 0.15
BAN_DELAY = 0.05
FLOW_TTL = 300.0
MAX_FLOWS = 128
MAX_JOB_SECONDS = 300.0
MATH_DIGITS = str.maketrans('0123456789', '𝟬𝟭𝟮𝟯𝟰𝟱𝟲𝟳𝟴𝟵')
DENIED = '⛔ این دستور فقط برای مالک یا ادمین ثبت‌شدهٔ همین گروه مجاز است.'


def number(value):
    return str(value).translate(MATH_DIGITS)


def _text(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value or '')).replace('ي', 'ی').replace('ك', 'ک').replace('\u200c', ' ').split())


def command(value):
    value = _text(value)
    if value[:1] in ('!', '/'):
        value = value[1:]
    for prefix, kind in (('بررسی اخراج نام', 'preview'), ('اخراج نام', 'kick'), ('سکوت نام', 'removed')):
        if value == prefix or value.startswith((prefix + ' ', prefix + ':')):
            return kind, value[len(prefix):].lstrip(' :').strip()
    if value == 'لغو اخراج نام':
        return 'cancel', ''
    return None



def name_key(value):
    """Fold decorative Unicode without guessing different real letters.

    Compatibility letter styles, combining strike/underline/diacritics,
    tatweel, separators, punctuation and emoji do not change the letter key.
    Keep every actual letter/digit in order: no fuzzy matching, homoglyph
    guessing, deleting intervening words, or compressing repeated real letters.
    """
    from modules.profile_guard.matcher import normalize as fold_unicode
    value = fold_unicode(value)
    value = unicodedata.normalize('NFKD', value).casefold()
    return ''.join(c for c in value if c.isalnum()
                   and not unicodedata.category(c).startswith('M'))


def _literal_name_key(value):
    # Preserve symbol-only targets instead of reducing them to an empty key
    # (which would otherwise match everybody). This is literal, not visual OCR.
    value = normalize_name(unicodedata.normalize('NFKC', str(value or '')))
    return ''.join(c for c in value.casefold() if not c.isspace()
                   and not unicodedata.category(c).startswith(('M', 'C')))


def matches(phrase, display):
    wanted = name_key(phrase)
    if wanted:
        return wanted in name_key(display)
    wanted = _literal_name_key(phrase)
    return bool(wanted) and wanted in _literal_name_key(display)


def _display(user):
    return ' '.join(filter(None, (getattr(user, 'first_name', None),
                                 getattr(user, 'last_name', None))))


def authorized(chat_id, user_id, username=None):
    if user_id is None or isinstance(user_id, bool):
        return False
    try:
        if int(str(user_id)) <= 0:
            return False
    except (ValueError, TypeError):
        return False
    if support_access.is_support_group_owner(chat_id, user_id):
        return True
    owner = get_group_owner(chat_id)
    return ((owner is not None and not isinstance(owner, bool)
             and str(owner) == str(user_id))
            or is_admin(chat_id, user_id, username))



def _active_for_actor(chat_id, user_id):
    return (is_active(chat_id)
            or support_access.is_support_group_owner(chat_id, user_id))


def restricted(chat_id, user_id, phrase):
    # A pending numeric selection must not bypass a command restriction added
    # after the initial command/menu. Fail closed if the guard cannot read.
    from modules.manage_features.command_restrict import blocked_command
    return blocked_command(chat_id, user_id, 'اخراج نام ' + phrase) is not None


def _state(bot):
    state = getattr(bot, '_name_kick_state', None)
    if not isinstance(state, dict):
        state = bot._name_kick_state = {'flows': {}, 'job': None}
    now = time.monotonic()
    for key, flow in list(state['flows'].items()):
        if now - flow['at'] > FLOW_TTL:
            state['flows'].pop(key, None)
    return state


def _key(chat_id, user_id):
    return normalize_group_id(chat_id), str(user_id)


def interested(bot, chat_id, user_id, text):
    return bool(command(text) or _key(chat_id, user_id) in _state(bot)['flows'])


def _payload(text, quotes):
    entities = [types.MessageEntityBold(offset=0, length=len(text.encode('utf-16-le')) // 2)]
    # Find sections in order so a user phrase cannot shift a repeated section.
    start = 0
    for section in quotes:
        index = text.index(section, start)
        entities.append(types.MessageEntityBlockquote(
            offset=len(text[:index].encode('utf-16-le')) // 2,
            length=len(section.encode('utf-16-le')) // 2))
        start = index + len(section)
    return text, entities


def menu():
    header = '⎋ اخراج کردن جمعی'
    rows = [f'{number(i)}- ⦄ اسکن {number(i * 100)} نفر اول ⦃' for i in (1, 2, 3)]
    text = (header + '\n\n'
            'قبل از شروع فرایند اخراج مستقیم تایین کنید چه\n'
            'تعدادی از اعضا اسکن شوند برای پیدا شدن نام ؟\n\n' + '\n'.join(rows))
    return _payload(text, [header, *rows])


@dataclass
class Result:
    scanned: int = 0
    banned: int = 0
    failed: int = 0
    complete: bool = False
    stopped: bool = False
    matched: int = 0
    exempt: int = 0


def summary(phrase, result):
    header = ('✅ انجام شد اسکن تمام و کاربران اخراج شدند' if result.complete
              else '⚠️ اسکن کامل نشد؛ نتیجهٔ انجام‌شده تا این لحظه')
    if result.complete and result.banned == 0:
        header = 'ℹ️ اسکن تمام شد؛ کاربری اخراج نشد'
    if result.complete and result.failed:
        header = '⚠️ اسکن تمام شد؛ برخی اخراج‌ها ناموفق بودند'
    if result.stopped:
        header = '⎋ عملیات متوقف شد؛ نتیجهٔ انجام‌شده تا این لحظه'
    text = (f'{header}\n\n'
            f'〄 - اسکن تعداد : {number(result.scanned)} نفر\n'
            f'〄 - تعداد موفق اخراج : {number(result.banned)} نفر\n'
            f'〄 - نام مورد نظر : {phrase}\n'
            f'〄 - اسکن ناموفق : {number(result.failed)}')
    return _payload(text, [header])


async def _reply(bot, event, payload):
    text, entities = payload
    sender = getattr(bot, 'outgoing_sender', None)
    if sender is not None:
        # Use the real bounded command queue, never background shedding/P0.
        accepted = sender.enqueue_reply(event, text, priority=1,
                                        formatting_entities=entities)
        if not accepted:
            _log(bot, 'response queue rejected', error=True)
        return accepted
    await event.reply(text, formatting_entities=entities)
    return True


def _log(bot, message, *, error=False):
    logger = getattr(bot, 'logger', None)
    if logger:
        try:
            (logger.log_error if error else logger.log_info)('NAME KICK ' + message)
        except Exception:
            pass


def _role_id(role):
    peer = getattr(role, 'peer', role)
    value = getattr(peer, 'user_id', None)
    return value if type(value) is int and value > 0 else None


async def _channel(bot, chat_id):
    peer = group_peer(bot, chat_id)
    if not isinstance(peer, types.InputPeerChannel):
        peer = await asyncio.wait_for(bot.client.get_input_entity(peer), READ_TIMEOUT)
    if not isinstance(peer, types.InputPeerChannel):
        raise ValueError('bounded participant pages require a channel group')
    return peer, types.InputChannel(peer.channel_id, peer.access_hash)


async def snapshot(bot, chat_id, limit, cancelled):
    """No get_participants/count RPC, no full scan, at most three raw reads."""
    if limit not in (100, 200, 300):
        raise ValueError('invalid scan limit')
    peer, channel = await _channel(bot, chat_id)
    selected, seen, offset = [], set(), 0
    for _ in range(limit // PAGE_SIZE):
        if cancelled():
            break
        page = await asyncio.wait_for(bot.client(functions.channels.GetParticipantsRequest(
            channel=channel, filter=types.ChannelParticipantsRecent(),
            offset=offset, limit=min(PAGE_SIZE, limit - len(selected)), hash=0)), READ_TIMEOUT)
        rows = getattr(page, 'participants', None)
        users = getattr(page, 'users', None)
        if not isinstance(rows, (list, tuple)) or not isinstance(users, (list, tuple)) or len(rows) > PAGE_SIZE:
            raise ValueError('invalid participants page')
        if not rows:
            count = getattr(page, 'count', None)
            if type(count) is not int or count > offset:
                raise ValueError('empty page without end evidence')
            break
        _log(bot, f'page source=GetParticipants filter=Recent offset={offset} returned={len(rows)} requested={limit}')
        by_id = {getattr(u, 'id', None): u for u in users}
        for role in rows:
            uid = _role_id(role)
            user = by_id.get(uid)
            if uid is None or uid in seen or user is None:
                raise ValueError('duplicate or incomplete participants page')
            seen.add(uid)
            selected.append((user, role))
        offset += len(rows)
        count = getattr(page, 'count', None)
        if type(count) is int and count < offset:
            raise ValueError('inconsistent participant count')
        if len(selected) >= limit or (type(count) is int and offset >= count):
            break
        if len(rows) < PAGE_SIZE:
            # Do not claim exhaustion without positive server end evidence.
            if type(count) is not int:
                raise ValueError('short page without end evidence')
        await asyncio.sleep(PAGE_DELAY)
    else:
        if len(selected) < limit and not cancelled():
            raise ValueError('server page cap prevented the selected scan')
    return peer, selected


def protection_reason(bot, chat_id, actor, user, role):
    """Return an exemption reason, or None for a positively identified member.

    ChannelParticipantBanned is also the TL role of a *muted/restricted but
    still present* member. It is not by itself evidence of admin privilege,
    departure or a completed ban. Never relax unknown/left/native-admin roles.
    """
    uid = getattr(user, 'id', None)
    if type(uid) is not int or uid <= 0:
        return 'invalid_user'
    if str(uid) == str(actor):
        return 'command_actor'
    if is_self_target(user, bot=bot):
        return 'bot_self'
    if is_global_owner(uid):
        return 'global_owner'
    if support_access.is_support_group_owner(chat_id, uid):
        return 'support_group_owner'
    if str(uid) == str(get_group_owner(chat_id)):
        return 'registered_owner'
    if is_admin(chat_id, uid, getattr(user, 'username', None)):
        return 'registered_admin'
    if is_vip(chat_id, uid):
        return 'vip'
    if _role_id(role) != uid:
        return 'role_identity_mismatch'
    if isinstance(role, types.ChannelParticipantCreator):
        return 'native_creator'
    if isinstance(role, types.ChannelParticipantAdmin):
        return 'native_admin'
    if isinstance(role, types.ChannelParticipant):
        return None
    if isinstance(role, types.ChannelParticipantBanned):
        rights = getattr(role, 'banned_rights', None)
        if (getattr(role, 'left', None) is True
                or getattr(rights, 'view_messages', None) is True):
            return 'left_or_already_banned'
        # from_reader explicitly decodes the left bit into bool. Missing or
        # malformed metadata is UNKNOWN, not a license for a destructive RPC.
        if (getattr(role, 'left', None) is False
                and isinstance(rights, types.ChatBannedRights)
                and getattr(rights, 'view_messages', None) in (None, False)):
            return None
        return 'unverified_restriction'
    if isinstance(role, types.ChannelParticipantSelf):
        return 'self_role'
    if isinstance(role, types.ChannelParticipantLeft):
        return 'departed_member'
    return 'unknown_role'


def protected(bot, chat_id, actor, user, role):
    return protection_reason(bot, chat_id, actor, user, role) is not None


_REASON_TEXT = {
    'invalid_user': 'شناسه نامعتبر',
    'command_actor': 'صادرکننده فرمان',
    'bot_self': 'خود ربات',
    'global_owner': 'مالک سراسری',
    'registered_owner': 'مالک ثبت‌شده',
    'support_group_owner': 'پشتیبان گروه',
    'registered_admin': 'ادمین ثبت‌شده',
    'vip': 'VIP',
    'role_identity_mismatch': 'عدم تطابق شناسه و نقش',
    'native_creator': 'سازنده گروه',
    'native_admin': 'ادمین واقعی گروه',
    'left_or_already_banned': 'خارج‌شده یا ازقبل بن‌شده',
    'unverified_restriction': 'اطلاعات محدودیت نامعتبر یا ناقص',
    'self_role': 'نقش Self غیرقابل‌تأیید',
    'departed_member': 'عضو خارج‌شده',
    'unknown_role': 'نوع نقش ناشناخته',
}


async def _job(bot, event, chat_id, actor, username, phrase, limit, control):
    from modules.outgoing_sender import detach_from_dispatch
    detach_from_dispatch()
    result = Result()
    state = _state(bot)
    started = time.monotonic()
    exemption_reasons = Counter()
    try:
        if known_bot_id(bot=bot) is None:
            raise ValueError('verified bot identity unavailable')
        def stopped():
            return (control['cancel'] or not authorized(chat_id, actor, username)
                    or not _active_for_actor(chat_id, actor)
                    or restricted(chat_id, actor, phrase)
                    or time.monotonic() - started >= MAX_JOB_SECONDS)
        peer, members = await snapshot(bot, chat_id, limit, stopped)
        for user, role in members:
            if stopped():
                result.stopped = True
                break
            result.scanned += 1
            display = _display(user)
            if not matches(phrase, display):
                continue
            result.matched += 1
            reason = protection_reason(bot, chat_id, actor, user, role)
            if reason is not None:
                result.exempt += 1
                exemption_reasons[reason] += 1
                continue
            try:
                # Always ban: the group's automatic punishment/mute setting
                # must not convert this explicit manual command into a mute.
                ok = await bot.admin_actions.force_ban_user(
                    chat_id, user.id, reason=f'اخراج نام {phrase}', user=user, chat=peer)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                result.failed += 1
                _log(bot, f'ban failed error={type(error).__name__}', error=True)
                # Flood waits/transport ambiguity: never retry/re-ban blindly.
                if getattr(error, 'seconds', None) is not None:
                    result.stopped = True
                    break
                continue
            if ok:
                result.banned += 1
                try:
                    from modules.group_stats import add_kick
                    from modules import user_history, banned_storage
                    banned_storage.add_banned(
                        chat_id, user.id, username=getattr(user, 'username', None),
                        display_name=display, reason=f'اخراج نام {phrase}', source='manual')
                    add_kick(chat_id)
                    user_history.add_kick(chat_id, user, f'اخراج نام {phrase}')
                except Exception as error:
                    _log(bot, f'audit failed error={type(error).__name__}', error=True)
            else:
                result.failed += 1
            await asyncio.sleep(BAN_DELAY)
        result.stopped = result.stopped or stopped()
        try:
            from modules.admin_tools import log_action
            log_action(chat_id, {'id': actor, 'username': username},
                       f'اخراج نام {phrase}',
                       note=f'scanned={result.scanned} banned={result.banned} failed={result.failed}')
        except Exception as error:
            _log(bot, f'admin audit failed error={type(error).__name__}', error=True)
        result.complete = not result.stopped
    except asyncio.CancelledError:
        _log(bot, 'job cancelled; an in-flight write may be unconfirmed', error=True)
        raise
    except Exception as error:
        result.failed += 1
        _log(bot, f'scan failed error={type(error).__name__} code={getattr(error, "code", None)}', error=True)
    finally:
        try:
            await _reply(bot, event, summary(phrase, result))
        finally:
            state['job'] = None
        _log(bot, f'exemption_reasons={dict(exemption_reasons)}')
        _log(bot, f'finished scanned={result.scanned} matched={result.matched} exempt={result.exempt} banned={result.banned} failed={result.failed} complete={result.complete}')
    return result


async def _preview_job(bot, event, chat_id, actor, username, phrase, control):
    """Read only: show the actual first ten names and compare name matching.

    Never infer that these entries equal the native app's visual sort order.
    The user can compare this sample with that screen without banning anyone.
    """
    from modules.outgoing_sender import detach_from_dispatch
    detach_from_dispatch()
    state = _state(bot)
    def stopped():
        return (control['cancel'] or not authorized(chat_id, actor, username)
                or not _active_for_actor(chat_id, actor)
                or restricted(chat_id, actor, phrase))
    try:
        _peer, members = await snapshot(bot, chat_id, 100, stopped)
        if stopped():
            await event.reply('⎋ بررسی بدون اخراج متوقف شد؛ هیچ بن انجام نشد.')
            return
        old = sum(bool(normalize_name(phrase)) and
                  normalize_name(phrase) in normalize_name(_display(u)) for u, _r in members)
        matched = sum(matches(phrase, _display(u)) for u, _r in members)
        reasons = Counter()
        role_types = Counter()
        for user, role in members:
            if matches(phrase, _display(user)):
                role_types[type(role).__name__] += 1
                reason = protection_reason(bot, chat_id, actor, user, role)
                if reason is not None:
                    reasons[reason] += 1
        exempt = sum(reasons.values())
        header = '🔎 بررسی فقط‌خواندنی؛ هیچ کاربری بن نشد'
        text = (f'{header}\n\n'
                'منبع: GetParticipants / Recent — ترتیب سرور، نه ترتیب تأییدشدهٔ برنامه\n'
                f'اعضای دریافت‌شده: {number(len(members))}\n'
                f'تطبیق روش قبلی: {number(old)}\n'
                f'تطبیق با حذف تزئینات، فاصله و نیم‌فاصله: {number(matched)}\n'
                f'مطابقِ محافظت‌شده: {number(exempt)}\n'
                f'مطابقِ قابل اخراج: {number(matched - exempt)}\n\n')
        if reasons:
            text += 'علت کنارگذاشتن نام‌های مطابق:\n'
            for reason, count in sorted(reasons.items()):
                text += f'{_REASON_TEXT[reason]}: {number(count)}\n'
            text += '\n'
        text += 'نوع نقش نام‌های مطابق در پاسخ سرور:\n'
        for role_type, count in sorted(role_types.items()):
            text += f'{role_type}: {number(count)}\n'
        text += ('\nاین فقط نمونهٔ ده نام اول است؛ تعداد اسکن بالاتر نوشته شده.\n'
                 'با بالای تب اعضا مقایسه کنید:\n')
        for i, (user, _role) in enumerate(members[:10], 1):
            name = ' '.join(_display(user).split())[:120] or '(نام خالی)'
            text += f'{number(i)}. {name}\n'
        await _reply(bot, event, _payload(text.rstrip(), [header]))
        _log(bot, f'preview_exemptions={dict(reasons)} roles={dict(role_types)}')
        _log(bot, f'preview source=GetParticipants filter=Recent scanned={len(members)} old_matches={old} matches={matched} exempt={exempt} writes=0')
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _log(bot, f'preview failed error={type(error).__name__}', error=True)
        await event.reply('❌ بررسی فهرست اعضا کامل نشد؛ هیچ کاربری بن نشد.')
    finally:
        state['job'] = None


async def handle(bot, event, chat_id, user_id, sender, text):
    if chat_id is None or getattr(event, 'is_private', False):
        return False
    state = _state(bot)
    key = _key(chat_id, user_id)
    cmd = command(text)
    flow = state['flows'].get(key)
    if not cmd and flow is None:
        return False
    if (getattr(event, 'is_edit', False) or getattr(event, '_is_edited_message', False)
            or getattr(getattr(event, 'message', None), 'edit_date', None)):
        return True
    username = getattr(sender, 'username', None)
    if not authorized(chat_id, user_id, username):
        state['flows'].pop(key, None)
        await event.reply(DENIED)
        return True
    if not _active_for_actor(chat_id, user_id):
        state['flows'].pop(key, None)
        await event.reply('❌ گروه فعال نیست؛ عملیات انجام نشد.')
        return True
    if cmd and cmd[0] == 'removed':
        await event.reply('قابلیت «سکوت نام» حذف شده است؛ از «اخراج نام عبارت» استفاده کنید.')
        return True
    if cmd and cmd[0] == 'cancel':
        state['flows'].pop(key, None)
        job = state['job']
        if job and job['key'] == key:
            job['cancel'] = True
        await event.reply('⎋ درخواست لغو ثبت شد؛ عملیات جاری پایان می‌یابد و بن بعدی آغاز نمی‌شود.')
        return True
    active_phrase = cmd[1] if cmd else flow['phrase']
    if restricted(chat_id, user_id, active_phrase):
        state['flows'].pop(key, None)
        await event.reply('⛔ اجرای دستور اخراج نام برای شما محدود شده است.')
        return True
    if state['job'] is not None:
        await event.reply('⏳ یک اسکن اخراج نام در حال اجراست؛ پس از پایان آن دوباره تلاش کنید.')
        return True
    if cmd:
        phrase = cmd[1]
        if not (name_key(phrase) or _literal_name_key(phrase)) or len(phrase) > 100:
            await event.reply('نام مورد نظر را وارد کنید؛ مثال: اخراج نام بیو چک')
            return True
        if cmd[0] == 'preview':
            state['flows'].pop(key, None)
            control = {'key': key, 'cancel': False}
            state['job'] = control
            try:
                control['task'] = asyncio.create_task(_preview_job(
                    bot, event, chat_id, user_id, username, phrase, control))
            except BaseException:
                state['job'] = None
                raise
            return True
        if len(state['flows']) >= MAX_FLOWS:
            state['flows'].pop(next(iter(state['flows'])))
        state['flows'][key] = {'phrase': phrase, 'at': time.monotonic()}
        if not await _reply(bot, event, menu()):
            state['flows'].pop(key, None)
        return True
    selection = _text(text)
    selection = ''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in selection)
    limit = {'1': 100, '2': 200, '3': 300, '100': 100, '200': 200, '300': 300}.get(selection)
    if limit is None:
        if selection and not selection.isdigit():
            return False  # Other commands remain available; no workflow trap.
        await event.reply('یکی از گزینه‌های 𝟭، 𝟮 یا 𝟯 را بفرستید؛ برای لغو: لغو اخراج نام')
        return True
    state['flows'].pop(key, None)
    control = {'key': key, 'cancel': False}
    state['job'] = control  # Claim synchronously before creating/awaiting task.
    try:
        control['task'] = asyncio.create_task(_job(bot, event, chat_id, user_id,
                                                 username, flow['phrase'], limit, control))
    except BaseException:
        state['job'] = None
        raise
    return True
