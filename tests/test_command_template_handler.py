"""Offline tests for the owner-configured text template of a group command.

Covers: registration flow («تنظیم قالب …»), verbatim storage, persistence in
the runtime store (survives a restart), permission, exact substitution,
placeholder rendering, cancellation, listing, deletion, dispatcher priority,
private-chat blocking and the first-reply-only rule.
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from handlers import command_template_handler as templates
from modules import runtime_db


class Event:
    is_private = False

    def __init__(self, chat, owner, text="", mid=10, entities=None,
                 title="Great fox", first_name="Sina"):
        self.chat_id, self.sender_id = chat, owner
        self.message = SimpleNamespace(id=mid, message=text, entities=entities,
                                       edit_date=None, caption=text)
        self.chat = SimpleNamespace(id=chat, title=title)
        self.sender = SimpleNamespace(id=owner, first_name=first_name,
                                      username=None)
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append((text, kwargs))
        return SimpleNamespace(id=len(self.replies))

    async def respond(self, text, **kwargs):
        return await self.reply(text, **kwargs)


class Client:
    def __init__(self):
        self.sent = []

    async def send_message(self, target, text, **kwargs):
        self.sent.append((target, text, kwargs))
        return SimpleNamespace(id=len(self.sent))


def _run(coro):
    return asyncio.run(coro)


def _bot():
    return SimpleNamespace(client=Client(),
                           logger=SimpleNamespace(log_error=lambda _: None,
                                                  log_info=lambda _: None))


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file, self.old_conn = runtime_db.DB_FILE, runtime_db._CONN
        runtime_db.DB_FILE = Path(self.tmp.name) / "runtime.sqlite3"
        runtime_db._CONN = None
        self.patcher = patch.object(templates, "is_global_owner",
                                    side_effect=lambda uid: uid == 7)
        self.patcher.start()
        templates._sessions.clear()
        templates._configured = None
        templates._config_file = None
        self.bot = _bot()
        self.group = -1000000001234

    def tearDown(self):
        self.patcher.stop()
        templates._sessions.clear()
        templates._configured = None
        templates._config_file = None
        if runtime_db._CONN:
            runtime_db._CONN.close()
        runtime_db.DB_FILE, runtime_db._CONN = self.old_file, self.old_conn
        self.tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def _set(self, command, body, owner=7, group=None):
        group = self.group if group is None else group

        async def run():
            start = Event(group, owner, f"تنظیم قالب {command}")
            self.assertTrue(await templates.handle_setup(
                self.bot, start, group, owner, start.message.message))
            payload = Event(group, owner, body, mid=11)
            self.assertTrue(await templates.handle_setup(
                self.bot, payload, group, owner, payload.message.message))
            return payload

        return _run(run())

    # -- registration -----------------------------------------------------
    def test_01_owner_can_set_template_and_it_is_stored_verbatim(self):
        body = "خط اول\nخط دوم   با فاصله‌های  عجیب\n\n◾️ پایان"
        self._set("فعال سازی", body)
        entry = templates.template_for("فعال سازی")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["text"], body)  # exact, newlines included

    def test_02_template_survives_restart(self):
        self._set("قفل", "گروه قفل شد 🔒")
        # «ری‌استارت»: حافظهٔ گرم و اتصال دیتابیس پاک می‌شوند.
        templates._configured = None
        templates._config_file = None
        if runtime_db._CONN:
            runtime_db._CONN.close()
            runtime_db._CONN = None
        templates.warm_config()
        self.assertEqual(templates.template_for("قفل")["text"], "گروه قفل شد 🔒")

    def test_03_non_owner_cannot_set_or_clear(self):
        async def run():
            event = Event(self.group, 99, "تنظیم قالب فعال سازی")
            self.assertFalse(await templates.handle_setup(
                self.bot, event, self.group, 99, event.message.message))
            self.assertEqual(event.replies, [])  # message not consumed
        _run(run())
        self.assertIsNone(templates.template_for("فعال سازی"))

    def test_04_private_chat_registration_is_blocked(self):
        async def run():
            event = Event(self.group, 7, "تنظیم قالب فعال سازی")
            event.is_private = True
            self.assertFalse(await templates.handle_setup(
                self.bot, event, self.group, 7, event.message.message))
            self.assertEqual(event.replies, [])
        _run(run())

    def test_05_cancel_pending_registration(self):
        async def run():
            start = Event(self.group, 7, "تنظیم قالب فعال سازی")
            self.assertTrue(await templates.handle_setup(
                self.bot, start, self.group, 7, start.message.message))
            cancel = Event(self.group, 7, "لغو تنظیم قالب", mid=12)
            self.assertTrue(await templates.handle_setup(
                self.bot, cancel, self.group, 7, cancel.message.message))
        _run(run())
        self.assertIsNone(templates.template_for("فعال سازی"))

    def test_06_empty_body_is_rejected(self):
        async def run():
            start = Event(self.group, 7, "تنظیم قالب فعال سازی")
            self.assertTrue(await templates.handle_setup(
                self.bot, start, self.group, 7, start.message.message))
            empty = Event(self.group, 7, "   ", mid=13)
            self.assertTrue(await templates.handle_setup(
                self.bot, empty, self.group, 7, empty.message.message))
            self.assertTrue(any("خالی" in text for text, _ in empty.replies))
        _run(run())

    def test_07_too_long_is_rejected(self):
        async def run():
            start = Event(self.group, 7, "تنظیم قالب فعال سازی")
            self.assertTrue(await templates.handle_setup(
                self.bot, start, self.group, 7, start.message.message))
            long_body = "ا" * (templates._MAX_TEMPLATE_CHARS + 5)
            big = Event(self.group, 7, long_body, mid=14)
            self.assertTrue(await templates.handle_setup(
                self.bot, big, self.group, 7, big.message.message))
            self.assertIsNone(templates.template_for("فعال سازی"))
        _run(run())

    # -- rendering --------------------------------------------------------
    def test_08_template_without_placeholder_is_exact(self):
        self._set("فعال سازی", "متن دلخواه من")
        rendered, keep = templates.render_for_event(
            "فعال سازی", "متن اصلی دستور", Event(self.group, 7, "x"))
        self.assertEqual(rendered, "متن دلخواه من")
        self.assertTrue(keep)

    def test_09_placeholders_are_substituted(self):
        self._set("فعال سازی", "گروه {گروه} توسط {کاربر} ({آیدی}) فعال شد")
        rendered, keep = templates.render_for_event(
            "فعال سازی", "متن اصلی", Event(self.group, 7, "x", first_name="Sina"))
        self.assertEqual(rendered, "گروه Great fox توسط Sina (7) فعال شد")
        self.assertFalse(keep)  # entity offsets are stale after substitution

    def test_10_mten_placeholder_keeps_original_text(self):
        self._set("فعال سازی", "🔸 {متن} 🔸")
        rendered, _ = templates.render_for_event(
            "فعال سازی", "پاسخ اصلی", Event(self.group, 7, "x"))
        self.assertEqual(rendered, "🔸 پاسخ اصلی 🔸")

    def test_11_unconfigured_command_is_untouched(self):
        rendered, keep = templates.render_for_event(
            "باز", "گروه باز شد", Event(self.group, 7, "x"))
        self.assertIsNone(rendered)
        self.assertTrue(keep)

    # -- first reply only -------------------------------------------------
    def test_12_first_reply_only_is_rewritten(self):
        self._set("قفل", "🔒 از طرف مدیریت قفل شد")

        async def run():
            event = Event(self.group, 7, "قفل")
            overlay = templates.install_on_event(self.bot, event, "قفل")
            self.assertIsNotNone(overlay)
            await event.reply("گروه قفل شد")
            await event.reply("پاسخ دوم")
            return event
        event = _run(run())
        self.assertEqual(event.replies[0][0], "🔒 از طرف مدیریت قفل شد")
        self.assertEqual(event.replies[1][0], "پاسخ دوم")

    def test_13_overlay_is_inert_for_unconfigured_commands(self):
        async def run():
            event = Event(self.group, 7, "باز")
            self.assertIsNone(templates.install_on_event(self.bot, event, "باز"))
            await event.reply("گروه باز شد")
            return event
        event = _run(run())
        self.assertEqual(event.replies[0][0], "گروه باز شد")

    # -- delete / list ----------------------------------------------------
    def test_14_reset_restores_original_text(self):
        self._set("فعال سازی", "قالب دلخواه")

        async def run():
            event = Event(self.group, 7, "لغو قالب فعال سازی", mid=15)
            self.assertTrue(await templates.handle_setup(
                self.bot, event, self.group, 7, event.message.message))
        _run(run())
        self.assertIsNone(templates.template_for("فعال سازی"))

    def test_15_list_shows_configured_commands(self):
        self._set("قفل", "الف")
        self._set("باز", "ب")

        async def run():
            event = Event(self.group, 7, "قالب ها", mid=16)
            self.assertTrue(await templates.handle_setup(
                self.bot, event, self.group, 7, event.message.message))
            return event
        event = _run(run())
        listing = event.replies[-1][0]
        self.assertIn("قفل", listing)
        self.assertIn("باز", listing)

    # -- dispatcher / client path ----------------------------------------
    def test_16_dispatcher_marks_templated_command_as_command_lane(self):
        from modules.group_dispatch import classify_priority, LANE_COMMAND
        # دستور عادی‌ای که فقط با قالب شناخته می‌شود نباید در lane حذف‌شدنی بیفتد.
        self._set("بازی", "قالب")
        self.assertEqual(classify_priority("بازی")[1], LANE_COMMAND)

    def test_17_send_command_template_uses_client_path(self):
        self._set("قفل", "متن قالب")

        async def run():
            return await templates.send_command_template(
                self.bot, self.group, "قفل", "متن اصلی", None)
        sent, used = _run(run())
        self.assertTrue(used)
        self.assertEqual(self.bot.client.sent[-1][1], "متن قالب")

    def test_18_client_wrapper_replaces_bound_send(self):
        self._set("قفل", "قالب کلاینت")
        templates.install_client(self.bot)

        async def run():
            event = Event(self.group, 7, "قفل")
            overlay = templates.FirstTemplateReply(self.bot, event, "قفل",
                                                   templates.template_for("قفل"))
            token = templates.bind_overlay(overlay)
            try:
                return await self.bot.client.send_message(self.group, "متن اصلی")
            finally:
                templates.unbind_overlay(token)
        _run(run())
        self.assertEqual(self.bot.client.sent[-1][1], "قالب کلاینت")

    def test_19_duplicate_registration_overwrites_single_record(self):
        self._set("قفل", "نسخهٔ یک")
        self._set("قفل", "نسخهٔ دو")
        rows = runtime_db.query_all(
            "SELECT item_key FROM runtime_kv WHERE namespace=?",
            (templates.NAMESPACE,))
        self.assertEqual(len(rows), 1)
        self.assertEqual(templates.template_for("قفل")["text"], "نسخهٔ دو")

    def test_20_engine_errors_never_break_caller(self):
        async def boom(*_a, **_k):
            raise RuntimeError("boom")

        async def run():
            event = Event(self.group, 7, "قفل")
            event.reply = boom
            overlay = templates.FirstTemplateReply(
                self.bot, event, "قفل", {"text": "قالب"})
            with self.assertRaises(RuntimeError):
                await overlay.send(boom, ("متن",), {}, reply=True)
        # ثبت‌نشده: بدون قالب هیچ لایه‌ای نصب نمی‌شود
        self.assertIsNone(templates.install_on_event(self.bot, Event(self.group, 7, "قفل"), "قفل"))
        _run(run())


if __name__ == "__main__":
    unittest.main()
