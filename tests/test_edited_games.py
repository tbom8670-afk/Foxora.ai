# -*- coding: utf-8 -*-
"""تست‌های سه بازیِ ویرایش‌پیامی: ذهن خوان، رمزنگار، قلبینو.

تمرکزِ تست‌ها روی چیزهایی است که در سفارش صریح آمده بود:

* حجمِ بانک‌ها (۱۲۰ مجموعهٔ عددی، ۱۲۰ مجموعهٔ کلمه، ۲۰۰ سؤال قلبینو).
* پاسخِ عددی/کلمه‌ای با چشم‌پوشی از فاصله، کاما و ارقامِ فارسی.
* سه مرحلهٔ رمزنگار و باز شدنِ مرحلهٔ بعد فقط با پاسخِ درست.
* چهار قلب، کم شدنِ قلب با پاسخِ غلط، توقف روی صفر و بی‌جایزه بودنِ باخت.
* تک‌بار بودنِ جایزه (پاسخِ دوم نشستی پیدا نمی‌کند).
* انتخابِ سؤالِ دیده‌نشده برای هر کاربر و اعلامِ شفافِ شروعِ دورِ تازه.
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.fox_games import codebreaker, heartino, mind_reader
from modules.fox_games.edited_games_bank import (
    NUMBER_SETS,
    QUESTIONS,
    TOTAL_QUESTIONS,
    WORD_SETS,
)


# ---------------------------------------------------------------------------
# ابزارِ تست
# ---------------------------------------------------------------------------
def _isolate(module_name, store, tmp_path):
    """state و تاریخچهٔ هر بازی را به یک فایلِ موقت منتقل می‌کند."""
    store._active.clear()
    store._locks.clear()
    store._tasks.clear()
    store.file = tmp_path / f"{module_name}_state.json"
    store._disk_probe = 0.0


def _isolate_all(tmp_path):
    _isolate("mind_reader", mind_reader.STORE, tmp_path)
    _isolate("codebreaker", codebreaker.STORE, tmp_path)
    _isolate("heartino", heartino.STORE, tmp_path)
    mind_reader._HISTORY = {}
    mind_reader._HISTORY_FILE = tmp_path / "mind_recent.json"
    codebreaker._PICKS._data = {}
    codebreaker._PICKS.file = tmp_path / "codebreaker_recent.json"


class FakeProgress:
    """جانشینِ ``economy.game_progress`` با همان سه تابعِ موردِ استفاده."""

    def __init__(self):
        self.seen_map = {}
        self.cycles = {}

    def seen(self, chat_id, user_id, game):
        return set(self.seen_map.get((chat_id, user_id, game), set()))

    def mark_seen(self, chat_id, user_id, game, item):
        bucket = self.seen_map.setdefault((chat_id, user_id, game), set())
        bucket.add(str(item))
        return len(bucket)

    def start_new_cycle(self, chat_id, user_id, game):
        self.seen_map[(chat_id, user_id, game)] = set()
        key = (chat_id, user_id, game)
        self.cycles[key] = self.cycles.get(key, 0) + 1
        return self.cycles[key]


# ---------------------------------------------------------------------------
# بانک‌ها
# ---------------------------------------------------------------------------
def test_banks_have_the_required_size():
    assert len(NUMBER_SETS) == 120
    assert len(WORD_SETS) == 120
    assert TOTAL_QUESTIONS >= 200
    assert len({tuple(row) for row in NUMBER_SETS}) == 120
    assert len(set(WORD_SETS)) == 120
    assert len({row[0] for row in QUESTIONS}) == TOTAL_QUESTIONS


def test_every_question_has_a_definite_answer():
    for text, answer, alts in QUESTIONS:
        assert text.strip()
        assert str(answer).strip()
        assert isinstance(alts, tuple)


# ---------------------------------------------------------------------------
# ذهن خوان
# ---------------------------------------------------------------------------
def test_mind_reader_number_answer_accepts_persian_digits_and_commas(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -1001, 11
    state = mind_reader.start(chat_id, user_id, "علی", mode="numbers", count=3)
    assert state is not None
    assert len(state["items"]) == 3
    state["phase"] = "answer"
    mind_reader.STORE.put(state)

    items = state["items"]
    persian = "، ".join(
        "".join("۰۱۲۳۴۵۶۷۸۹"[int(ch)] for ch in item) for item in items)
    result = mind_reader.check(chat_id, user_id, persian)
    assert result["status"] == "correct"
    assert result["reward"] == mind_reader.REWARD == 4


def test_mind_reader_wrong_order_is_wrong_and_shows_the_answer(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -1002, 12
    state = mind_reader.start(chat_id, user_id, "سارا", mode="numbers", count=4)
    state["phase"] = "answer"
    mind_reader.STORE.put(state)

    reversed_items = list(reversed(state["items"]))
    result = mind_reader.check(chat_id, user_id, " ".join(reversed_items))
    assert result["status"] == "wrong"
    assert result["reward"] == 0
    assert "متأسفانه اشتباه کردی" in result["text"]
    from modules.fox_games.edited_games_core import fa
    assert all(fa(item) in result["text"] for item in state["items"])


def test_mind_reader_prize_is_paid_only_once(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -1003, 13
    state = mind_reader.start(chat_id, user_id, "مهدی", mode="numbers", count=3)
    state["phase"] = "answer"
    mind_reader.STORE.put(state)
    answer = " ".join(state["items"])

    first = mind_reader.check(chat_id, user_id, answer)
    second = mind_reader.check(chat_id, user_id, answer)
    assert first["status"] == "correct"
    assert second["status"] == "none"
    assert mind_reader.has_active(chat_id, user_id) is False


def test_mind_reader_word_mode_shows_words_and_checks_the_whole_phrase(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -1004, 14
    state = mind_reader.start(chat_id, user_id, "نگار", mode="words")
    assert state["mode"] == "words"
    assert len(state["items"]) >= 4, "عبارت باید ۴ تا ۵ کلمه داشته باشد"
    state["phase"] = "answer"
    mind_reader.STORE.put(state)

    phrase = " ".join(state["items"])
    # بدونِ «و» هم پذیرفته می‌شود (فاصله/کاما/نویسه‌های فارسی تفاوتی ندارند).
    without_and = " ".join(word for word in state["items"] if word != "و")
    result = mind_reader.check(chat_id, user_id, without_and)
    assert result["status"] == "correct", phrase


def test_mind_reader_display_edits_one_message_in_order(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -1005, 15
    state = mind_reader.start(chat_id, user_id, "کاوه", mode="numbers", count=3)
    state["delay"] = 0.0

    seen = []

    async def edit(text, parts=()):
        seen.append(text)
        return True

    original = mind_reader.READY_SECONDS
    mind_reader.READY_SECONDS = 0.0
    try:
        asyncio.run(mind_reader.run_display(edit, state))
    finally:
        mind_reader.READY_SECONDS = original

    # «آماده باش» را روتر می‌فرستد؛ اینجا یک فریم برای هر آیتم + پرسشِ پایانی
    assert len(seen) == len(state["items"]) + 1
    for index, item in enumerate(state["items"]):
        from modules.fox_games.edited_games_core import fa
        assert fa(item) in seen[index]
    assert "چه اعدادی مشاهده کردی" in seen[-1]
    live = mind_reader.current(chat_id, user_id)
    assert live is not None and live["phase"] == "answer"
    mind_reader.reset_all(chat_id)


def test_mind_reader_does_not_repeat_the_previous_set(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -1006, 16
    signatures = []
    for _ in range(6):
        state = mind_reader.start(chat_id, user_id, "پویا", mode="numbers",
                                  count=4)
        signatures.append(state["signature"])
        mind_reader.reset_all(chat_id)
    for before, after in zip(signatures, signatures[1:]):
        assert before != after


def test_mind_reader_refuses_a_second_run_for_the_same_user(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -1007, 17
    assert mind_reader.start(chat_id, user_id, "لیلا") is not None
    assert mind_reader.start(chat_id, user_id, "لیلا") is None
    # کاربرِ دیگر در همان گروه state جدا دارد.
    assert mind_reader.start(chat_id, 99, "مریم") is not None
    mind_reader.reset_all(chat_id)


# ---------------------------------------------------------------------------
# رمزنگار
# ---------------------------------------------------------------------------
def test_codebreaker_has_three_stages_object_name_secret(tmp_path):
    _isolate_all(tmp_path)
    state = codebreaker.start(-2001, 21, "آرش")
    kinds = [stage["kind"] for stage in state["stages"]]
    assert kinds == ["object", "name", "secret"]
    for stage in state["stages"]:
        assert stage["scrambled"] != stage["answer"]
        assert sorted(stage["scrambled"]) == sorted(stage["answer"])


def test_codebreaker_stage_two_opens_only_after_stage_one(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -2002, 22
    state = codebreaker.start(chat_id, user_id, "سعید")
    first_answer = state["stages"][0]["answer"]

    wrong = codebreaker.answer(chat_id, user_id, "چیزی که نیست")
    assert wrong["status"] == "hint"
    assert wrong["stage"] == 0
    assert "راهنما" in wrong["text"]

    opened = codebreaker.answer(chat_id, user_id, first_answer)
    assert opened["status"] == "correct"
    assert opened["stage"] == 1
    live = codebreaker.current(chat_id, user_id)
    assert live["stage"] == 1 and live["stages"][0]["solved"] is True


def test_codebreaker_three_correct_answers_pay_once(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -2003, 23
    state = codebreaker.start(chat_id, user_id, "شیرین")
    answers = [stage["answer"] for stage in state["stages"]]

    assert codebreaker.answer(chat_id, user_id, answers[0])["status"] == "correct"
    assert codebreaker.answer(chat_id, user_id, answers[1])["status"] == "correct"
    final = codebreaker.answer(chat_id, user_id, answers[2])
    assert final["status"] == "finished"
    assert final["reward"] == 10
    assert "تبریک" in final["text"]
    assert codebreaker.answer(chat_id, user_id, answers[2])["status"] == "none"


def test_codebreaker_three_wrong_tries_end_the_run_without_prize(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -2004, 24
    state = codebreaker.start(chat_id, user_id, "بابک")
    for _ in range(codebreaker.MAX_TRIES - 1):
        assert codebreaker.answer(chat_id, user_id, "غلط")["status"] == "hint"
    failed = codebreaker.answer(chat_id, user_id, "غلط")
    assert failed["status"] == "failed"
    assert failed["reward"] == 0
    assert state["stages"][0]["answer"] in failed["text"]
    assert codebreaker.has_active(chat_id, user_id) is False


def test_codebreaker_picks_a_different_object_each_run(tmp_path):
    _isolate_all(tmp_path)
    chat_id, user_id = -2005, 25
    objects = []
    for _ in range(5):
        state = codebreaker.start(chat_id, user_id, "شیما")
        objects.append(state["stages"][0]["answer"])
        codebreaker.reset_all(chat_id)
    assert len(set(objects)) == len(objects)


# ---------------------------------------------------------------------------
# قلبینو
# ---------------------------------------------------------------------------
def _fake_progress(monkeypatch=None):
    progress = FakeProgress()
    heartino.game_progress = progress
    return progress


def test_heartino_five_correct_answers_win_ten_bronze(tmp_path):
    _isolate_all(tmp_path)
    progress = _fake_progress()
    chat_id, user_id = -3001, 31
    state = heartino.start(chat_id, user_id, "مینا")
    assert state["hearts"] == 4
    assert len(state["questions"]) == 5

    answers = [row["answer"] for row in state["questions"]]
    for answer in answers[:-1]:
        result = heartino.answer(chat_id, user_id, answer)
        assert result["status"] == "correct"
    final = heartino.answer(chat_id, user_id, answers[-1])
    assert final["status"] == "won"
    assert final["reward"] == 10
    assert heartino.answer(chat_id, user_id, answers[-1])["status"] == "none"
    # هر پنج سؤال در تاریخچهٔ کاربر ثبت شده‌اند.
    assert len(progress.seen(chat_id, user_id, heartino.GAME)) == 5


def test_heartino_four_wrong_answers_lose_the_game(tmp_path):
    _isolate_all(tmp_path)
    _fake_progress()
    chat_id, user_id = -3002, 32
    state = heartino.start(chat_id, user_id, "لیلا")
    heart = 4
    for _ in range(3):
        result = heartino.answer(chat_id, user_id, "پاسخ غلط")
        assert result["status"] == "wrong"
        heart -= 1
        assert result["hearts"] == heart
    lost = heartino.answer(chat_id, user_id, "پاسخ غلط")
    assert lost["status"] == "lost"
    assert lost["reward"] == 0
    assert "قلب‌ها تمام شد" in lost["text"]
    assert state["questions"][0]["answer"] in lost["text"]
    assert heartino.has_active(chat_id, user_id) is False


def test_heartino_correct_answer_never_costs_a_heart(tmp_path):
    _isolate_all(tmp_path)
    _fake_progress()
    chat_id, user_id = -3003, 33
    state = heartino.start(chat_id, user_id, "رویا")
    heartino.answer(chat_id, user_id, state["questions"][0]["answer"])
    live = heartino.current(chat_id, user_id)
    assert live["hearts"] == 4


def test_heartino_questions_never_repeat_for_the_same_user(tmp_path):
    _isolate_all(tmp_path)
    progress = _fake_progress()
    chat_id, user_id = -3004, 34
    asked = []
    for _ in range(4):
        state = heartino.start(chat_id, user_id, "سمیرا")
        asked.extend(row["index"] for row in state["questions"])
        heartino.reset_all(chat_id)
    assert len(asked) == len(set(asked)) == 20
    assert len(progress.seen(chat_id, user_id, heartino.GAME)) == 20
    # کاربرِ دیگر تاریخچهٔ خودش را دارد و تاریخچهٔ این کاربر مانعش نمی‌شود.
    other = heartino.start(chat_id, 77, "کوثر")
    assert len(progress.seen(chat_id, 77, heartino.GAME)) == 5


def test_heartino_announces_a_new_cycle_when_the_bank_is_used_up(tmp_path):
    _isolate_all(tmp_path)
    progress = _fake_progress()
    chat_id, user_id = -3005, 35
    # همهٔ سؤال‌ها جز ۳ عدد «دیده‌شده» علامت می‌خورند.
    for index in range(TOTAL_QUESTIONS - 3):
        progress.mark_seen(chat_id, user_id, heartino.GAME, f"q{index}")

    state = heartino.start(chat_id, user_id, "زهرا")
    assert state["new_cycle"] is True
    text, _parts = heartino.frame_question(state, note=heartino.CYCLE_NOTICE)
    assert "دورِ تازه" in text
    assert progress.cycles[(chat_id, user_id, heartino.GAME)] == 1
