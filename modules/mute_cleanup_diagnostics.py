"""Task-local release diagnostics, one bounded private report per failed job.

No raw exception strings, tracebacks, request reprs, user lists, environment,
access hashes or sessions in messages. Only allowlisted stage labels, sanitized
exception class names, numeric RPC codes and uppercase RPC error identifiers.
"""
from __future__ import annotations

import asyncio
import contextvars
import re
from collections import Counter

from modules.owner_check import get_owner, is_global_owner
from modules.owner_private import resolve_private_owner_peer, peer_user_id

FAILURE_SINK = contextvars.ContextVar('mute_cleanup_failure_sink', default=None)
RPC_NAMES = frozenset({
    'USER_ID_INVALID', 'PEER_ID_INVALID', 'CHANNEL_INVALID', 'CHAT_ADMIN_REQUIRED',
    'USER_ADMIN_INVALID', 'USER_NOT_PARTICIPANT', 'CHANNEL_PRIVATE', 'FLOOD_WAIT',
    'NOT_FOUND', 'RPC_CALL_FAIL', 'AUTH_KEY_UNREGISTERED', 'SESSION_REVOKED',
    'SESSION_EXPIRED', 'CHAT_WRITE_FORBIDDEN', 'USER_BANNED_IN_CHANNEL',
})


def record(stage, error=None):
    sink = FAILURE_SINK.get()
    if sink is not None:
        sink(stage, error)


LABELS = {
    'resolve_group': 'شناسایی گروه کیک', 'membership': 'بررسی عضویت کیک',
    'ban_rpc': 'رد درخواست بن دائمی', 'ban_false': 'پاسخ منفی بن دائمی',
    'ban_empty_ack': 'پاسخ خالی بن دائمی', 'ban_circuit': 'توقف موقت مسیر بن',
    'ban_timeout': 'پایان مهلت بن دائمی',
    'resolve_user': 'شناسایی کاربر', 'resolve_chat': 'شناسایی گروه',
    'recover_restricted': 'بازیابی شناسه از فهرست محدودشدگان همین گروه',
    'unmute_rpc': 'رد درخواست رفع سکوت', 'unmute_false': 'پاسخ ناموفق بدون جزئیات',
    'rpc_empty_ack': 'پاسخ خالی سرور', 'rpc_false_ack': 'پاسخ منفی سرور',
    'circuit_open': 'توقف موقت درخواست به‌علت خطاهای قبلی',
    'action_timeout': 'پایان مهلت رفع سکوت', 'target_timeout': 'پایان مهلت کاربر',
    'invalid_record': 'شناسهٔ نامعتبر در فهرست', 'commit': 'ذخیره‌سازی/پاکسازی وضعیت',
    'cancelled': 'لغو عملیات', 'self_protected': 'حفاظت از حساب ربات',
    'status': 'ارسال/ویرایش وضعیت', 'job': 'خطای اجرای پاکسازی',
    'unban_rpc': 'رد درخواست رفع بن', 'unban_false': 'پاسخ ناموفق رفع بن بدون جزئیات',
    'native_list': 'خواندن بن‌شده‌های گروه از سروش',
}


class Summary:
    def __init__(self):
        self.causes = Counter()

    def add(self, stage, error=None):
        stage = stage if stage in LABELS else 'job'
        name = type(error).__name__ if error is not None else ''
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name) or re.search(r'gh[pousr]_', name, re.I):
            name = ''
        code = getattr(error, 'code', None)
        code = code if type(code) is int and 100 <= code <= 599 else None
        rpc = getattr(error, 'message', '')
        rpc = rpc if isinstance(rpc, str) and rpc in RPC_NAMES else ''
        key = (stage, name, code, rpc)
        if key not in self.causes and len(self.causes) >= 12:
            key = ('job', '', None, '')
        self.causes[key] += 1

    def text(self, chat_id, counts):
        # A group ID is enough to locate the incident; no untrusted group title
        # or user-supplied command text/exception body is included.
        try:
            group = str(int(chat_id))
        except (ValueError, TypeError):
            group = 'نامشخص'
        lines = ['⚠️ گزارش خطای پاک لیست سکوت', f'گروه: {group}',
                 f'کل: {counts.total} | آزادشده: {counts.released} | ناموفق: {counts.failed}',
                 f'بررسی‌شده: {counts.checked} | باقی‌مانده در صف: {counts.queued}',
                 f'محافظت‌شده: {counts.skipped}']
        for (stage, name, code, rpc), count in self.causes.most_common(12):
            details = ' / '.join(str(x) for x in (name, code, rpc) if x)
            lines.append(f'• {LABELS[stage]}: {count}' + (f' — {details}' if details else ''))
        lines.append('موارد ناموفق از فهرست حذف نشده‌اند. هیچ سشن یا رمزی در این گزارش نیست.')
        return '\n'.join(lines)[:3400]


async def deliver(bot, chat_id, counts, summary):
    """One send attempt, current global owner's validated user peer only."""
    if not (counts.failed or counts.error or counts.cancelled or counts.stopped or summary.causes):
        return False
    try:
        owner = int(get_owner()['user_id'])
        if not is_global_owner(owner):
            return False
        peer = await asyncio.wait_for(resolve_private_owner_peer(
            bot.client, logger=bot.logger, context='MUTE_CLEANUP_DIAGNOSTICS'), 15)
        if peer_user_id(peer) != owner or not is_global_owner(owner):
            return False
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
        token = DISPATCH_ACTIVE_VAR.set(False)
        try:
            result = await asyncio.wait_for(bot.client.send_message(
                peer, summary.text(chat_id, counts), parse_mode=None), 15)
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
        if result is None or result is False:
            raise RuntimeError('diagnostic send not acknowledged')
        try:
            from modules.owner_private import send_report_to_support
            await send_report_to_support(
                bot.client, summary.text(chat_id, counts),
                logger=bot.logger, context='MUTE_CLEANUP_DIAGNOSTICS',
                send_timeout=15)
        except Exception:
            pass
        return True
    except Exception as exc:
        # No public fallback and no automatic resend storm if private delivery
        # is forbidden/unavailable. Retain only a safe local failure class.
        bot.logger.log_error('MUTE CLEANUP OWNER REPORT FAILED type=' + type(exc).__name__)
        return False
