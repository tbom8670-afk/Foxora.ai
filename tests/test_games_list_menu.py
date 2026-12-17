# -*- coding: utf-8 -*-
"""«🎮 لیست بازی‌های روباه» باید سه بازیِ جدید را هم نشان دهد.

خواستهٔ کارفرما: عنوانِ سه بازی (قلبینو / رمزنگار / ذهن خوان) **Bold** باشد و
توضیحِ زیرشان ساده بماند — دقیقاً مثلِ ردیف‌های موجودِ همان لیست.

این تست هندلرِ واقعی را با همان bot/event قلابیِ ``test_entertainment_control``
اجرا می‌کند تا متن و spanهای Bold همان چیزی باشند که کاربر می‌بیند.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_entertainment_control import CHAT, _drive

#: (عنوان، توضیح) — عیناً همان چیزی که کارفرما خواست.
ROWS = (
    ("❤️ قلبینو", "4 قلب داری سعی کن با پاسخ صحیح سالم نگهشون داری"),
    ("🔐 رمزنگار", "رمز های شکسته رو حل کن و برنده صندوق گنج شو"),
    ("🧠 ذهن خوان",
     "اعداد یا کلماتی که گفته میشه رو تو ذهنت سریع نگه دار و به ترتیب بگو"),
)


def _u16(value):
    return len(value.encode("utf-16-le")) // 2


def _covered(text, offset, length):
    raw = text.encode("utf-16-le")
    return raw[offset * 2:(offset + length) * 2].decode("utf-16-le")


def _list_message():
    event, _bot = _drive("لیست بازی", 4242, chat_id=CHAT)
    pairs = [(text, kwargs) for text, kwargs in event.sent
             if "لیست بازی‌های روباه" in text]
    assert pairs, event.replies
    return pairs[0]


def test_the_three_new_games_are_rows_in_the_list():
    text, _kwargs = _list_message()
    for title, tagline in ROWS:
        assert f"{title}\n{tagline}\n" in text, title
    # ترتیبِ کارفرما: قلبینو، رمزنگار، ذهن خوان — و همه قبل از ردیف‌های قدیمی.
    positions = [text.index(title) for title, _ in ROWS]
    assert positions == sorted(positions)
    assert positions[-1] < text.index("⛵سرنخ")


def test_titles_are_bold_and_descriptions_are_plain():
    text, kwargs = _list_message()
    entities = kwargs.get("formatting_entities") or []
    spans = {(getattr(e, "offset", None), getattr(e, "length", None))
             for e in entities}

    for title, tagline in ROWS:
        start = text.index(title)
        title_span = (_u16(text[:start]), _u16(title))
        assert title_span in spans, title
        assert _covered(text, *title_span) == title
        # توضیح نباید Bold باشد.
        desc_start = text.index(tagline)
        desc_span = (_u16(text[:desc_start]), _u16(tagline))
        assert desc_span not in spans, tagline


def test_entities_stay_inside_the_text():
    text, kwargs = _list_message()
    total = _u16(text)
    for entity in kwargs.get("formatting_entities") or []:
        assert 0 <= entity.offset < total
        assert entity.offset + entity.length <= total
