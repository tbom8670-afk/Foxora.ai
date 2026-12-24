"""One bounded, sanitized current-owner-only operational report per failed purge."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar

from modules.mute_cleanup_diagnostics import Summary
from modules.owner_check import get_owner, is_global_owner
from modules.owner_private import resolve_private_owner_peer, peer_user_id

SINK = ContextVar('full_purge_diagnostics', default=None)
STAGES = {
    'get_messages': 'خواندن تاریخچه', 'delete_messages': 'حذف پیام',
    'status': 'پیام وضعیت', 'lock': 'قفل گروه', 'unlock': 'بازگرداندن قفل',
    'job': 'اجرای پاکسازی',
}


class Report:
    def __init__(self):
        self.stages = {}

    def add(self, stage, error=None):
        stage = stage if stage in STAGES else 'job'
        self.stages.setdefault(stage, Summary()).add('job', error)

    def text(self, chat_id, result):
        try:
            group = str(int(chat_id))
        except (TypeError, ValueError):
            group = 'نامشخص'
        # Reasons are internal enums/classifications, never exception bodies.
        reason = str(result.get('reason') or 'final_status_failed').split(':')[0]
        reasons = {
            'history_unavailable': 'تاریخچه در دسترس نبود',
            'read_error': 'خواندن تاریخچه متوقف شد',
            'verification_error': 'پایان تاریخچه قابل تأیید نبود',
            'status_unavailable': 'پیام وضعیت قابل ثبت نبود؛ حذف آغاز نشد',
            'final_status_failed': 'حذف تمام شد ولی پیام پایانی ویرایش نشد',
            'permission_revoked': 'مجوز درخواست‌کننده تغییر کرد؛ حذف آغاز نشد',
            'cancelled': 'عملیات لغو شد', 'unlock_failed': 'بازگرداندن قفل ناموفق بود',
        }
        lines = ['⚠️ گزارش خطای پاکسازی کامل', f'گروه: {group}',
                 'وضعیت: ' + reasons.get(reason, 'پاکسازی ناقص یا خطای اجرا'),
                 f'حذف با پاسخ سرور: {int(result.get("deleted", 0))}']
        if result.get('verified'):
            lines.append(f'باقی‌ماندهٔ مشاهده‌شده: {int(result.get("remaining", 0))}')
        else:
            lines.append('تأیید پایان تاریخچه: انجام نشده؛ تعداد باقی‌مانده قطعی نیست')
        for stage, summary in self.stages.items():
            for (_, name, code, rpc), count in summary.causes.most_common(2):
                detail = ' / '.join(str(v) for v in (name, code, rpc) if v)
                lines.append(f'• {STAGES[stage]}: {count}' + (f' — {detail}' if detail else ''))
        lines.append('هیچ سشن، رمز یا متن پیام‌های گروه در این گزارش نیست.')
        return '\n'.join(lines)[:3200]


def record(stage, error=None):
    sink = SINK.get()
    if sink is not None:
        sink.add(stage, error)


async def deliver(bot, chat_id, result, report):
    """Single private-send attempt, no group fallback or credential-bearing text."""
    try:
        owner = int(get_owner()['user_id'])
        if not is_global_owner(owner):
            return False
        peer = await asyncio.wait_for(resolve_private_owner_peer(
            bot.client, logger=getattr(bot, 'logger', None),
            context='FULL_PURGE_DIAGNOSTICS'), 15)
        if peer_user_id(peer) != owner or not is_global_owner(owner):
            return False
        from modules.outgoing_sender import DISPATCH_ACTIVE_VAR
        token = DISPATCH_ACTIVE_VAR.set(False)
        try:
            sent = await asyncio.wait_for(bot.client.send_message(
                peer, report.text(chat_id, result), parse_mode=None), 15)
            if sent is not None and sent is not False:
                try:
                    from modules.owner_private import send_report_to_support
                    await send_report_to_support(
                        bot.client, report.text(chat_id, result),
                        logger=getattr(bot, 'logger', None),
                        context='FULL_PURGE_DIAGNOSTICS', send_timeout=15)
                except Exception:
                    pass
            return sent is not None and sent is not False
        finally:
            DISPATCH_ACTIVE_VAR.reset(token)
    except Exception:
        return False
