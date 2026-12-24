"""هم‌مالکِ پشتیبانی: شناسهٔ ثابت SUPPORT_USER_ID مثل مالک سراسری دوم.

مالکِ اصلی از ``modules.owner_check`` می‌آید و پشتیبانی
(``modules.support_access.SUPPORT_USER_ID``) حالا داخل همان
``is_global_owner`` به‌عنوان مالک دوم احراز می‌شود؛ یعنی همهٔ دستورها و
کارهای ربات — «اطلاع رسانی»، «ارسال تبلیغات»، «تنظیم عکس»، گزارش‌ها و
بقیه — برایش مثل مالک اصلی باز است و کپیِ گزارش‌ها هم به پیوی خودش
می‌رود (``modules.owner_private``).

این ماژول همچنان کلید نشست اطلاع‌رسانی/تبلیغاتِ اپراتور («support:…»)
را جدا نگه می‌دارد تا نشستش حتی بعد از هم‌مالک شدن با نشست مالک اصلی
قاطی نشود، و توابع کمکیِ ترکیبی را برای تست‌ها فراهم می‌کند.

قراردادها
---------
* احراز هویت فقط با شناسهٔ عددی ثابت ``SUPPORT_USER_ID`` است، نه یوزرنیم.
* پیش‌نمایش، تایید و لغو فقط از همان چتی پذیرفته می‌شود که دستور از آن
  آمده و فقط از همان حساب اپراتور.
"""
from __future__ import annotations

from modules.owner_check import is_global_owner
from modules.support_access import SUPPORT_USER_ID, is_support


def is_support_operator(user):
    """آیا این کاربر اپراتور پشتیبانی است؟ (شناسهٔ عددی، نه یوزرنیم)"""
    return is_support(user)


def is_owner_or_support_operator(user, owner_check=None, support_check=None):
    """مالک سراسری یا اپراتور پشتیبانی.

    ``owner_check``/``support_check`` فقط برای تست‌هاست تا بتوانند هر دو
    تابع را با هم monkeypatch کنند.
    """
    owner = is_global_owner if owner_check is None else owner_check
    support = is_support_operator if support_check is None else support_check
    return bool(owner(user)) or bool(support(user))


def broadcast_state_key(user_id):
    """کلید نشست اطلاع‌رسانی/تبلیغات؛ برای اپراتور جدا از مالک اصلی.

    چکِ پشتیبانی عمداً **قبل از** مالک است: حتی بعد از هم‌مالک شدن، نشست
    اپراتور روی کلید «support:…» می‌ماند تا با نشست مالک اصلی قاطی نشود.
    برای هر حساب دیگری مقدار ورودی دست‌نخورده برمی‌گردد تا رفتار قبلی
    (و تست‌هایی که با شناسهٔ دلخواه کار می‌کنند) عوض نشود.
    """
    if is_support_operator(user_id):
        return f"support:{SUPPORT_USER_ID}"
    return user_id
