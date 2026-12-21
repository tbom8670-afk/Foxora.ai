"""اجازهٔ محدودِ «اپراتور پشتیبانی» برای اطلاع‌رسانی و ارسال تبلیغات.

پشتیبانی (``modules.support_access.SUPPORT_USER_ID``) از مالک سراسری
(``modules.owner_check``) جداست. مالک سراسری همه‌چیز را دارد؛ اپراتور
پشتیبانی فقط همین دو workflow را:

* «اطلاع رسانی» — پیام گروهی در گروه‌های فعال
* «ارسال تبلیغات» — پیام به پیوی کاربران

قراردادها
---------
* احراز هویت فقط با شناسهٔ عددی ثابت ``SUPPORT_USER_ID`` است، نه یوزرنیم.
* نشست‌ها و قفل ارسال برای اپراتور با کلید خودش نگه داشته می‌شود
  (``state_key``) تا با نشست مالک سراسری قاطی نشود؛ ولی قفل «یک ارسال
  همگانی در هر لحظه» سراسری است و برای همه یکسان عمل می‌کند.
* پیش‌نمایش، تایید و لغو فقط از همان چتی پذیرفته می‌شود که دستور از آن
  آمده و فقط از همان حساب اپراتور.
* هیچ اختیار دیگری (بسته/باز کردن گروه، کد تخفیف، مدیریت کاربران، …)
  به اپراتور داده نمی‌شود.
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
    """کلید نشست اطلاع‌رسانی/تبلیغات؛ برای اپراتور جدا از مالک سراسری.

    برای هر حساب دیگری مقدار ورودی دست‌نخورده برمی‌گردد تا رفتار قبلی
    (و تست‌هایی که با شناسهٔ دلخواه کار می‌کنند) عوض نشود.
    """
    if is_global_owner(user_id):
        return user_id
    if is_support_operator(user_id):
        return f"support:{SUPPORT_USER_ID}"
    return user_id
