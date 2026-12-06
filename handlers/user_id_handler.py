"""Minimal public sender-ID command."""


async def handle(event, bot_account_id=None):
    message = getattr(event, "message", None)
    text = getattr(message, "message", None) if message is not None else None
    if not isinstance(text, str) or " ".join(text.split()) != "شناسه ربات":
        return False

    # Never answer the userbot's own messages or reveal an unrelated chat ID.
    sender_id = getattr(event, "sender_id", None)
    if sender_id is None:
        sender_id = getattr(getattr(event, "sender", None), "id", None)
    if sender_id is None:
        try:
            sender = await event.get_sender()
            sender_id = getattr(sender, "id", None)
        except Exception:
            sender_id = None

    if getattr(event, "out", False):
        return True
    if bot_account_id is not None and str(sender_id) == str(bot_account_id):
        return True
    # Do not confuse a group/channel peer or an unknown identity with a user.
    if isinstance(sender_id, bool) or not str(sender_id or "").isascii() or not str(sender_id or "").isdigit() or int(sender_id) <= 0:
        await event.reply("❌ شناسه عددی شما قابل دریافت نیست.")
    else:
        await event.reply(f"شناسه عددی شما: {sender_id}")
    return True
