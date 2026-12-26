"""Foxora support identity: the constant numeric co-owner.

Authentication is the exact numeric Soroush user ID below, never a username.
``modules.owner_check`` treats this ID as a second global owner (full owner
parity, reports included); ``is_support_group_owner`` additionally keeps the
group-scoped virtual-owner role available.
"""
from __future__ import annotations

SUPPORT_USER_ID = 70355588
SUPPORT_USERNAME = "support_fox"  # مخفی: هرگز در متنِ ربات نمایش داده نمی‌شود؛ مالکِ ربات همیشه مالکِ اصلی است.


def _numeric_user_id(user):
    """Return an integer ID, rejecting names, booleans, and fractional IDs."""
    value = getattr(user, "id", user)
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def is_support(user) -> bool:
    """Whether ``user`` has the one numeric Foxora support identity."""
    return _numeric_user_id(user) == SUPPORT_USER_ID


def is_support_group_owner(chat_id, user) -> bool:
    """Whether support has its virtual registered-owner role in this group."""
    return chat_id is not None and is_support(user)


def can_assign_registered_owner(actor, target=None) -> bool:
    """Whether the fixed support ID may use the group-scoped «ثبت مالک» command.

    The caller must still verify that this is a group chat and use the global
    owner check for the global-owner path. This permission does not authorize
    «لغو مالک» or an ownership transfer.
    """
    return is_support(actor)
