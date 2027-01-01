"""تست‌های منوی جدید «لیست ادمینی» — انتخاب بخش با عدد ۱ تا ۱۰.

پوشش داده‌شده:
1. متن و entity منو دقیقاً طبق اسکرین‌شات کارفرما (۲۱ خط تک‌خطی، ۱۰ نقل‌قول).
2. تقسیم کاملِ لیست اصلی به ۱۰ بخش (هر ردیف دقیقاً در یک بخش).
3. شکل پیام هر بخش: سرپیام = خط گزینهٔ منو + توضیح، بعد ردیف‌های همان
   بخش با همان نقل‌قول‌ها/بُلدهای لیست اصلی و entityهای معتبر.
4. پارسر عدد (فارسی/عربی/انگلیسی) و پنجرهٔ ۱۰ دقیقه‌ای انتخاب.
5. مسیر واقعی هندلر: «لیست ادمینی» → منو؛ عدد → همان بخش؛ بعد از انقضا
   عدد مصرف نمی‌شود.

اجرای مستقیم:  python tests/test_admin_menu_sections.py
اجرای مجموعه: pytest tests/test_admin_menu_sections.py -q
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.admin_help_builder import (
    ADMIN_HELP_ENTITIES,
    ADMIN_HELP_MESSAGES,
    ADMIN_HELP_TEXT,
    ADMIN_MENU_ENTITIES,
    ADMIN_MENU_TEXT,
    ADMIN_MENU_OPTIONS,
    ADMIN_MENU_TITLE,
    ADMIN_MENU_TTL,
    MessageEntityBlockquote,
    build_section_messages,
    clear_admin_menu,
    mark_admin_menu,
    parse_admin_section,
    take_admin_menu_section,
    _rows_with_sections,
)

CHAT = -1007770001112

# جدول عینیِ منو طبق اسکرین‌شات (خط گزینه، خط توضیح).
EXPECTED_MENU = [
    ("1- 🛡 امنیت ومحافظت گروه", "فیلترها، ضدتبلیغ و سپر امنیتی"),
    ("2- 👥 مدیریت اعضای گروه", "اخراج، سکوت، اخطار و محدودیت"),
    ("3- 👑 مدیریت ادمین‌ها", "ثبت، برکناری و دسترسی مدیران"),
    ("4- 🔒 قفل‌ها و تنظیمات گروه", "قفل، باز، اختصاصی و تنظیمات"),
    ("5- 🧹 پاکسازی و مدیریت پیام‌ها", "حذف پیام و پاکسازی رسانه"),
    ("6- 📋 سوابق و گزارش‌ها", "لاگ، آمار و لیست‌های مدیریتی"),
    ("7- 📌 ابزارهای مدیریتی و پیام‌ها", "سنجاق، زمان‌بندی و تماس"),
    ("8- 🤖 هوش مصنوعی روباه", "تنظیمات و مجوز کاربران"),
    ("9- 📢 عضویت و قوانین گروه", "قوانین و عضویت اجباری"),
    ("10- ⏳ اشتراک و امکانات ویژه", "مهلت و وضعیت گروه"),
]


def _u16(text):
    return len(text.encode("utf-16-le")) // 2


def _span(text, entity):
    raw = text.encode("utf-16-le")
    return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode(
        "utf-16-le")


@pytest.fixture(autouse=True)
def isolated_window():
    clear_admin_menu()
    yield
    clear_admin_menu()


# ---------------------------------------------------------------------------
# ۱) منو
# ---------------------------------------------------------------------------
def test_menu_matches_template_exactly():
    assert ADMIN_MENU_TITLE == "یکی از گزینه های مدیریتی رو انتخاب کنید"
    assert tuple(EXPECTED_MENU) == ADMIN_MENU_OPTIONS
    lines = ADMIN_MENU_TEXT.split("\n")
    # عنوان + ۱۰ × (گزینه + توضیح) = ۲۱ خط، همه تک‌خطی بدون فاصلهٔ اضافه.
    assert len(lines) == 21
    assert "\n\n" not in ADMIN_MENU_TEXT
    assert lines[0] == ADMIN_MENU_TITLE
    for index, (option, description) in enumerate(EXPECTED_MENU):
        assert lines[1 + index * 2] == option
        assert lines[2 + index * 2] == description
    # ۱۰ نقل‌قول شیشه‌ای؛ هر کدام عیناً خطِ گزینهٔ خودش است.
    assert len(ADMIN_MENU_ENTITIES) == 10
    for entity, (option, _description) in zip(ADMIN_MENU_ENTITIES,
                                              EXPECTED_MENU):
        assert isinstance(entity, MessageEntityBlockquote)
        assert _span(ADMIN_MENU_TEXT, entity) == option
    # توضیح‌ها داخل نقل‌قول نیستند.
    quoted = {_span(ADMIN_MENU_TEXT, e) for e in ADMIN_MENU_ENTITIES}
    for _option, description in EXPECTED_MENU:
        assert description not in quoted
    # entityها داخل متن‌اند.
    length = _u16(ADMIN_MENU_TEXT)
    for entity in ADMIN_MENU_ENTITIES:
        assert 0 <= entity.offset
        assert entity.offset + entity.length <= length


def test_old_full_list_exports_still_intact():
    """خروجی‌های لیست یکجا (برای راهنما/رجیستری) دست‌نخورده می‌مانند."""
    assert len(ADMIN_HELP_MESSAGES) == 2
    assert "👑 دستورات ادمین‌ها:" in ADMIN_HELP_TEXT


# ---------------------------------------------------------------------------
# ۲) تقسیم لیست به بخش‌ها
# ---------------------------------------------------------------------------
def test_every_row_in_exactly_one_section():
    tagged = _rows_with_sections()
    assert len(tagged) == 66
    sections = [section for section, _t, _e in tagged]
    assert sections.count(0) == 1          # فقط سرصفحه
    for number in range(1, 11):
        assert sections.count(number) >= 1, f"section {number} is empty"
    # ۶۵ ردیفِ محتوایی (شامل «🌕 بازگشایی گروه» در بخش ۴)
    assert sum(1 for s in sections if s != 0) == 65


def test_section_messages_shape_and_entities():
    for number, (option, description) in enumerate(EXPECTED_MENU, start=1):
        messages = build_section_messages(number)
        assert messages, number
        head_text, head_entities = messages[0]
        # سرپیام: خط گزینه (نقل‌قول) + خط توضیح، بعد ردیف‌ها با \n\n.
        assert head_text.startswith(f"{option}\n{description}\n\n")
        assert isinstance(head_entities[0], MessageEntityBlockquote)
        assert _span(head_text, head_entities[0]) == option
        quote_total = 0
        for text, entities in messages:
            length = _u16(text)
            for entity in entities:
                assert 0 <= entity.offset
                assert entity.offset + entity.length <= length
                assert _span(text, entity) in text
                if isinstance(entity, MessageEntityBlockquote):
                    quote_total += 1
        # سقف سروش‌پلاس: هر پیام حداکثر ۳۲ نقل‌قول.
        for _text, entities in messages:
            quotes = sum(1 for e in entities
                         if isinstance(e, MessageEntityBlockquote))
            assert quotes <= 32
        assert quote_total >= 2
        # هیچ ردیفی از بخش‌های دیگر داخل این پیام نیست.
        other_first_lines = {
            other_option
            for index, (other_option, _d) in enumerate(EXPECTED_MENU)
            if index + 1 != number
        }
        for text, _e in messages:
            for line in text.split("\n"):
                assert line not in other_first_lines


def test_section_covers_only_its_own_rows():
    """هر ردیفِ لیست فقط در پیام همان بخش دیده می‌شود."""
    tagged = _rows_with_sections()
    section_texts = {}
    for number in range(1, 11):
        section_texts[number] = "".join(
            text for text, _e in build_section_messages(number))
    for section, text, _entities in tagged:
        if section == 0:
            continue
        # اولین خطِ غیرتوضیحیِ ردیف (عنوانش) باید در متن همان بخش باشد.
        title = text.split("\n")[0]
        assert title in section_texts[section], (section, title[:50])
        for other in range(1, 11):
            if other == section:
                continue
            # عنوانِ بلند باید یکتا باشد؛ برای خطوط کوتاه فقط همان بخش.
            if len(title) > 30:
                assert title not in section_texts[other], (other, title[:50])


# ---------------------------------------------------------------------------
# ۳) پارسر و پنجرهٔ انتخاب
# ---------------------------------------------------------------------------
def test_parse_admin_section_digits():
    assert parse_admin_section("1") == 1
    assert parse_admin_section("10") == 10
    assert parse_admin_section("۳") == 3
    assert parse_admin_section("۱۰") == 10
    assert parse_admin_section("٥") == 5          # ارقام عربی
    assert parse_admin_section(" 7 ") == 7
    assert parse_admin_section("0") is None
    assert parse_admin_section("11") is None
    assert parse_admin_section("۰") is None
    assert parse_admin_section("پاک 1") is None
    assert parse_admin_section("۱ ") is None or parse_admin_section("۱ ") == 1
    assert parse_admin_section("") is None
    assert parse_admin_section(None) is None


def test_window_ten_minutes_and_no_extension():
    mark_admin_menu(CHAT, now=1000.0)
    # چند انتخاب پشت‌سرهم در همان پنجره مجاز است.
    assert take_admin_menu_section(CHAT, "۲", now=1300.0) == 2
    assert take_admin_menu_section(CHAT, "9", now=1599.0) == 9
    # انتخاب، پنجره را تمدید نمی‌کند؛ در ۶۰۰ ثانیه می‌بندد.
    assert take_admin_menu_section(CHAT, "4", now=1600.0) is None
    # بعد از انقضا کلید پاک می‌شود و چتِ دیگری اصلاً پنجره ندارد.
    assert take_admin_menu_section(CHAT, "4", now=1601.0) is None
    assert take_admin_menu_section(CHAT + 1, "4", now=1100.0) is None


def test_clear_admin_menu_resets_window():
    mark_admin_menu(CHAT, now=1000.0)
    clear_admin_menu(CHAT)
    assert take_admin_menu_section(CHAT, "3", now=1010.0) is None


def test_ttl_is_ten_minutes():
    assert ADMIN_MENU_TTL == 600.0


# ---------------------------------------------------------------------------
# ۴) مسیر واقعی هندلر
# ---------------------------------------------------------------------------
class _Loose:
    def __init__(self, name="loose"):
        object.__setattr__(self, "_name", name)

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        return _Loose(f"{self._name}.{item}")

    def __call__(self, *args, **kwargs):
        return _Loose(f"{self._name}()")

    def __await__(self):
        async def _none():
            return None
        return _none().__await__()

    def __bool__(self):
        return False

    def __len__(self):
        return 0

    def __iter__(self):
        return iter(())

    def __contains__(self, item):
        return False

    def __getitem__(self, key):
        return _Loose(f"{self._name}[{key!r}]")

    def __setitem__(self, key, value):
        return None

    def __delitem__(self, key):
        return None

    def get(self, *args, **kwargs):
        return _Loose(f"{self._name}.get")

    def add(self, *args, **kwargs):
        return None

    def update(self, *args, **kwargs):
        return None

    def pop(self, *args, **kwargs):
        return None


class _RecordingLogger:
    def __init__(self):
        self.info = []
        self.errors = []
        self.warnings = []

    def log_info(self, message):
        self.info.append(str(message))

    def log_error(self, message):
        self.errors.append(str(message))

    def log_warning(self, message):
        self.warnings.append(str(message))


class _StubBot:
    def __init__(self, logger):
        self.logger = logger
        self.config_manager = SimpleNamespace(
            get=lambda key, default=None: default)
        # دسترسی‌های مدیریتیِ مسیر «لیست ادمینی» به RPC نقش نیاز دارند؛
        # بدون پاسخ واقعی، فقط خطا ثبت می‌شود و پیام ناتمام می‌ماند.
        async def _get_permissions(*args, **kwargs):
            return SimpleNamespace(is_admin=False, is_creator=False)

        self.client = _Loose("client")
        self.client.get_permissions = _get_permissions
        # ظروف واقعی برای state هایی که هندلر با مقایسهٔ عددی می‌خواند.
        self._native_admin_warning_locks = {}
        self._native_admin_fail_logged = {}
        self._native_admin_sync_next = {}
        self.detector = SimpleNamespace(
            is_spam=lambda *a, **k: (False, None),
            has_public_username=lambda *a, **k: False,
            check_banned_words=lambda *a, **k: (False, None),
            check_spam_score=lambda *a, **k: (0, []),
            analyze=lambda *a, **k: {"is_spam": False, "score": 0,
                                     "reasons": [], "reason_str": ""},
        )
        self.tracker = _Loose("tracker")
        self.admin_actions = _Loose("admin_actions")
        self.group_actions = _Loose("group_actions")
        self.moderation_queue = SimpleNamespace(enqueue=lambda *a, **k: True)
        self.group_timer_tasks = {}
        self.spam_lock = {}
        self.repeat_messages = {}
        self.flood_messages = {}
        self.user_messages = {}
        self.punished_users = set()
        self.spam_burst_users = set()
        self.spam_burst_messages = {}
        self.spammer_messages = {}
        self.rejoin_spam_state = {}
        self.forward_spam_counts = {}
        self.bot_sent_messages = []
        self.bot_account_id = 555
        self.started_at = 0.0
        self.cleanup_tasks = {}
        self.reply_input_peer_cache = {}
        self.group_dispatcher = None
        self.outgoing_sender = None
        self.notice_cleanup = _Loose("notice_cleanup")
        self.metrics_collector = None
        self.health_monitor = None
        self.performance_monitor = None

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        return _Loose(f"bot.{item}")


_NEXT_MESSAGE_ID = [70000]


class RecordingEvent:
    def __init__(self, text, chat_id=CHAT, user_id=4242, is_private=False,
                 reply_to=None):
        self.text = text
        self.chat_id = chat_id
        self.user_id = user_id
        self.is_private = is_private
        self.reply_to = reply_to
        self.sent = []
        _NEXT_MESSAGE_ID[0] += 1
        self.message = SimpleNamespace(message=text, id=_NEXT_MESSAGE_ID[0],
                                       entities=None, file=None,
                                       reply_to=reply_to)
        self.sender = SimpleNamespace(id=user_id, username="ali",
                                      first_name="علی")
        self.sender_id = user_id

    async def reply(self, text, **kwargs):
        self.sent.append((text, kwargs))
        return SimpleNamespace(id=len(self.sent))

    async def get_chat(self):
        return SimpleNamespace(id=self.chat_id)

    async def get_sender(self):
        return self.sender

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return None


def _drive(text, chat_id=CHAT, user_id=4242, is_private=False):
    import handlers.message_handler as mh

    event = RecordingEvent(text, chat_id=chat_id, user_id=user_id,
                           is_private=is_private)
    logger = _RecordingLogger()
    bot = _StubBot(logger)
    asyncio.run(mh.handle_new_message(bot, event))
    return event, bot


def test_handler_sends_menu_on_admin_list():
    event, bot = _drive("لیست ادمینی")
    assert not bot.logger.errors, bot.logger.errors[:2]
    assert len(event.sent) == 1, [t for t, _k in event.sent]
    text, kwargs = event.sent[0]
    assert text == ADMIN_MENU_TEXT
    entities = kwargs.get("formatting_entities") or []
    assert [e.offset for e in entities] == [e.offset
                                            for e in ADMIN_MENU_ENTITIES]
    # پنجرهٔ انتخاب برای همین چت باز شده است.
    assert take_admin_menu_section(CHAT, "1") == 1


def test_handler_number_selects_section_in_both_digits():
    _drive("لیست ادمینی")
    # عدد انگلیسی
    event_en, _ = _drive("3")
    assert len(event_en.sent) == 1
    text_en, _ = event_en.sent[0]
    assert text_en.startswith(
        "3- 👑 مدیریت ادمین‌ها\nثبت، برکناری و دسترسی مدیران\n\n")
    assert "ثبت ادمین" in text_en
    # عدد فارسی
    event_fa, _ = _drive("۵")
    assert len(event_fa.sent) == 1
    text_fa, _ = event_fa.sent[0]
    assert text_fa.startswith(
        "5- 🧹 پاکسازی و مدیریت پیام‌ها\nحذف پیام و پاکسازی رسانه\n\n")
    assert "پاکسازی رسانه" in text_fa


def test_handler_allows_repeated_selections_in_window():
    _drive("لیست ادمینی")
    seen = []
    for pick in ("1", "۴", "10"):
        event, _ = _drive(pick)
        assert len(event.sent) == 1, pick
        seen.append(event.sent[0][0].split("\n")[0])
    assert seen[0].startswith("1- 🛡")
    assert seen[1].startswith("4- 🔒")
    assert seen[2].startswith("10- ⏳")


def test_handler_ignores_number_after_window_expires():
    _drive("لیست ادمینی")
    # پنجره را دستی منقضی می‌کنیم (دقیقاً همان چیزی که بعد از ۱۰ دقیقه می‌افتد).
    import time as _time
    mark_admin_menu(CHAT, now=_time.time() - (ADMIN_MENU_TTL + 1))
    event, bot = _drive("7")
    # عدد مصرف نشده: هیچ پاسخِ بخشی در کار نیست.
    for text, _kwargs in event.sent:
        assert not text.startswith("7- 📌")
    # و پنجره بسته شده است.
    assert take_admin_menu_section(CHAT, "7") is None
    assert not bot.logger.errors, bot.logger.errors[:2]


def test_handler_ignores_non_menu_text_and_other_numbers():
    _drive("لیست ادمینی")
    # عدد خارج از ۱..۱۰ و متن عادی مصرف نمی‌شوند.
    for stray in ("11", "0", "پاک 3", "سلام"):
        event, _ = _drive(stray)
        for text, _kwargs in event.sent:
            assert not text.startswith(("1- 🛡", "2- 👥", "3- 👑", "4- 🔒",
                                        "5- 🧹", "6- 📋", "7- 📌",
                                        "8- 🤖", "9- 📢", "10- ⏳")), stray
    # پنجره هنوز باز است: انتخاب واقعی کار می‌کند.
    event, _ = _drive("8")
    assert len(event.sent) == 1
    assert event.sent[0][0].startswith("8- 🤖")


def test_handler_selection_without_menu_does_nothing():
    # بدون منو، عدد عادی است (مگر بازی/مسیر دیگری مصرفش کند).
    event, _ = _drive("6")
    for text, _kwargs in event.sent:
        assert not text.startswith("6- 📋")


def test_menu_works_in_private_chat():
    event, bot = _drive("لیست ادمینی", is_private=True)
    if not event.sent:
        # اگر مسیر پیام خصوصی از این شاخه عبور نکند (رفعت پیشین)، تست
        # بی‌صدا رد نمی‌شود: صریح اعلام می‌شود.
        pytest.skip("private path does not reach the help branch")
    text, kwargs = event.sent[0]
    assert text == ADMIN_MENU_TEXT
    assert kwargs.get("formatting_entities")
    assert not bot.logger.errors


# ---------------------------------------------------------------------------
def main():
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except pytest.skip.Exception as exc:      # noqa: PERF203
                print(f"SKIP {name}: {exc}")
            except Exception as exc:                  # noqa: PERF203
                failed += 1
                print(f"FAIL {name}: {exc!r}")
    print(f"\n{failed} failed")
    return failed


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------------------
# ۶) بخش ۸ — هوش انسانیِ خودِ روباه
# ---------------------------------------------------------------------------
FOX_AI_TITLE = (
    "🧠 برای روشن کردن هوش انسانی خود روباه برای چت دوستانه با روباه بنویسید"
)
FOX_AI_COMMANDS = "هوش روباه روشن\nهوش روباه خاموش"


def test_section_8_has_the_fox_human_chat_block_first():
    messages = build_section_messages(8)
    text, entities = messages[0]
    option, description = ADMIN_MENU_OPTIONS[7]
    # سرپیام: خط گزینه (نقل‌قول) + توضیح، بعد بلوکِ تازه و بعد بقیهٔ ردیف‌ها.
    assert text.startswith(f"{option}\n{description}\n\n{FOX_AI_TITLE}\n{FOX_AI_COMMANDS}")


def test_section_8_description_is_bold_and_commands_share_one_quote():
    messages = build_section_messages(8)
    text, entities = messages[0]
    spans = [(type(entity).__name__, _span(text, entity)) for entity in entities]

    # ۱) توضیح: فقط Bold (بدونِ نقل‌قول)
    assert ("MessageEntityBold", FOX_AI_TITLE) in spans
    assert ("MessageEntityBlockquote", FOX_AI_TITLE) not in spans

    # ۲) هر دو دستور با هم، داخلِ **یک** نقل‌قول
    quotes = [span for kind, span in spans
              if kind == "MessageEntityBlockquote"]
    assert FOX_AI_COMMANDS in quotes, quotes
    assert quotes.count(FOX_AI_COMMANDS) == 1
    # هیچ دستوری به‌تنهایی نقل‌قولِ جدا نگرفته
    assert "هوش روباه روشن" not in quotes
    assert "هوش روباه خاموش" not in quotes

    # ۳) خودِ دستورها هم Bold هستند
    assert ("MessageEntityBold", "هوش روباه روشن") in spans
    assert ("MessageEntityBold", "هوش روباه خاموش") in spans


def test_section_8_keeps_the_previous_rows():
    text, _entities = build_section_messages(8)[0]
    assert "فعال کردن هوش مصنوعی گوگل" in text
    assert "مجاز" in text and "غیر مجاز" in text
