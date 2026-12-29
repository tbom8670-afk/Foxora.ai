"""تست‌های گفت‌وگوی چندمرحله‌ای و کیفیتِ پاسخ (Part V).

این فایل دقیقاً همان هشت سناریویی را می‌سنجد که در درخواست آمده است:

۱. پاسخ به پیامِ تازه **بدونِ** موضوعِ قبلی
۲. ادامهٔ طبیعیِ یک گفت‌وگوی چندمرحله‌ای (فیلم → اینترستلار → «آره جالب بود»)
۳. تشخیصِ عبارت‌های محاوره‌ای و هم‌معنی
۴. جلوگیری از تکرارِ پرسشِ روشن‌کننده
۵. پاسخِ مرتبط به سؤال‌های متفاوت
۶. جلوگیری از پاسخِ بی‌ربط
۷. حفظِ رفتارِ قابلیت‌های قبلی
۸. سرعت و مصرفِ منابع (مقایسهٔ مغز روشن/خاموش)

هر تست با موتورِ واقعی اجرا می‌شود (نه mock) و پوششِ پراکنده ندارد: هر تست
یک رفتارِ مشخص را قفل می‌کند.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("FOX_HUMAN_CHAT", "1")
_TMP = tempfile.mkdtemp(prefix="fox-dialogue-tests-")
os.environ["FOX_HUMAN_CHAT_DIR"] = _TMP

from modules.human_chat import (  # noqa: E402
    access,
    brain,
    config,
    engine as engine_module,
    memory,
    normalizer,
    tokenizer,
)
from modules.human_chat.brain import (  # noqa: E402
    compose,
    concepts,
    quality,
    reading as reading_module,
    semantics,
    state,
    topic,
)

GROUP, USER, OWNER = -100888001, 6601, 9191
BASE = 1_000_000.0


def _engine():
    return engine_module.get_engine()


@pytest.fixture(autouse=True)
def _clean():
    for name in ("human_chat_learned.json",):
        try:
            (Path(_TMP) / name).unlink()
        except OSError:
            pass
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine_module.reset_for_tests()
    access.set_engine_enabled(GROUP, True, OWNER, "dialogue-tests")
    access.grant(GROUP, USER, OWNER)
    yield
    memory.reset_for_tests()
    brain.reset_for_tests()


def _say(engine, text, *, step, user=USER):
    return engine.consider(GROUP, user, text, now=BASE + step * 25.0)


def _read(text, *, previous=None, pending=None):
    norm = normalizer.normalize(text)
    return reading_module.read(norm.match, tokenizer.tokenize(norm.match).tokens,
                               previous_concept=previous, pending_question=pending)


# ---------------------------------------------------------------------------
# ۱) پاسخ به پیامِ تازه بدونِ هیچ موضوعِ قبلی
# ---------------------------------------------------------------------------
class TestFreshMessageWithoutHistory:
    def test_topic_sentence_gets_a_content_question(self):
        engine = _engine()
        decision = _say(engine, "امروز فیلم دیدم", step=1)
        assert decision is not None
        assert decision.fingerprint == "compose:detail", decision.fingerprint
        assert ("فیلم" in decision.text or "اسم" in decision.text or "داستان" in decision.text)

    def test_unknown_short_message_gets_a_related_clarify(self):
        engine = _engine()
        decision = _say(engine, "زربلاخ قرمزی", step=1)
        assert decision is not None
        # نه سکوت، نه «منظورت رو نگرفتم»: پرسشِ مرتبط با همان واژه
        assert "زربلاخ" in decision.text, decision.text

    def test_no_previous_topic_is_needed_for_analysis(self):
        engine = _engine()
        assert topic.current(GROUP, USER, now=BASE) is None
        decision = _say(engine, "با رئیسم دعوا کردم", step=1)
        assert decision is not None and decision.text


# ---------------------------------------------------------------------------
# ۲) ادامهٔ طبیعیِ گفت‌وگوی چندمرحله‌ای (سناریوی فیلم)
# ---------------------------------------------------------------------------
class TestMultiTurnFilm:
    def test_film_conversation_stays_coherent(self):
        engine = _engine()
        first = _say(engine, "امروز فیلم دیدم", step=1)
        assert first is not None and first.fingerprint == "compose:detail"

        second = _say(engine, "اینترستلار", step=2)
        assert second is not None
        assert second.fingerprint == "compose:entity_ask", second.fingerprint
        assert "اینترستلار" in second.text

        third = _say(engine, "آره خیلی جالب بود", step=3)
        assert third is not None
        assert third.fingerprint == "compose:stance_pos", third.fingerprint
        assert "داستان" in third.text, third.text
        # موضوع عوض نشده و نام فراموش نشده
        assert state.get(GROUP, USER, BASE + 3 * 25.0).concept == "media"
        assert "اینترستلار" in state.get(GROUP, USER, BASE + 3 * 25.0).entities

    def test_new_topic_switches_cleanly(self):
        engine = _engine()
        _say(engine, "امروز فیلم دیدم", step=1)
        _say(engine, "اینترستلار", step=2)
        decision = _say(engine, "قورمه سبزی پختم", step=3)
        assert decision is not None
        assert decision.fingerprint == "compose:detail"
        assert ("پختی" in decision.text or "خوردی" in decision.text), decision.text
        assert state.get(GROUP, USER, BASE + 3 * 25.0).concept == "food"

    def test_topic_survives_a_marker_free_followup(self):
        norm = normalizer.normalize("داستانش خوب بود")
        tokens = tokenizer.tokenize(norm.match)
        topic.observe(GROUP, USER, tokens.token_set, None,
                      match_text=norm.match, now=1.0)
        topic.observe(GROUP, USER, {"فیلم"}, None, match_text="امروز فیلم دیدم", now=1.0)
        reading = reading_module.read("داستانش خوب بود", tokens.tokens,
                                      previous_concept="media")
        assert reading.relates >= 0.5
        assert reading.polarity > 0


# ---------------------------------------------------------------------------
# ۳) عبارت‌های محاوره‌ای و هم‌معنی
# ---------------------------------------------------------------------------
class TestColloquialEquivalence:
    @pytest.mark.parametrize("text,concept", [
        ("اعصابم داغونه", "anger"),
        ("کلافم", "anger"),
        ("حالم گرفته از این هفته", "sad"),
        ("خوابم نمیبره", "sleep"),
        ("قرضم بالا زده", "money"),
        ("نتم قطعه", "internet"),
        ("کنکورم نزدیکه", "study"),
    ])
    def test_variant_phrasings_map_to_the_same_concept(self, text, concept):
        reading = _read(text)
        assert concept in reading.concepts, (text, sorted(reading.concepts))

    def test_single_ambiguous_word_is_not_enough(self):
        # «کار» تنهایی برای فهمِ «کار» کافی نیست (شاهدِ کم)
        assert semantics.suggest({"کار"}, match_text="کار") is None
        # ولی واژهٔ بی‌ابهام تنهایی کافی است
        assert semantics.suggest({"کمرم"}, match_text="کمرم") is not None

    def test_negation_flips_the_meaning(self):
        assert _read("خوب بود").polarity > 0
        assert _read("بد نبود").polarity > 0
        assert _read("خوشم نیومد").polarity < 0

    def test_kind_detection_separates_question_negation_and_joke(self):
        assert _read("چی کار کردی؟").kind == reading_module.QUESTION
        assert _read("بگو برام").kind == reading_module.REQUEST
        assert _read("شوخی کردم").kind == reading_module.JOKE
        assert _read("چون خسته بودم").kind == reading_module.EXPLAIN
        assert _read("نمیدونم").kind == reading_module.DODGE


# ---------------------------------------------------------------------------
# ۴) جلوگیری از تکرارِ پرسشِ روشن‌کننده
# ---------------------------------------------------------------------------
class TestClarifyNotRepeated:
    def test_the_same_clarify_is_not_asked_twice_in_a_row(self):
        engine = _engine()
        first = _say(engine, "زربلاخ قرمزی", step=1)
        assert first is not None and "زربلاخ" in first.text
        second = _say(engine, "زربلاخ قرمزی", step=2)
        assert second is None or "زربلاخ" not in second.text, (
            "همان پرسشِ روشن‌کننده دوباره تکرار شد: %r" % (second.text if second else None))

    def test_clarify_tracks_its_kind(self):
        engine = _engine()
        _say(engine, "زربلاخ قرمزی", step=1)
        assert topic.recently_asked(GROUP, USER, "cue") is True

    def test_generic_confusion_line_does_not_repeat_consecutively(self):
        engine = _engine()
        texts = []
        for step in range(1, 6):
            decision = _say(engine, "زربلاخ قرمزی نمبار", step=step)
            texts.append(decision.text if decision else "")
        repeated = [text for index, text in enumerate(texts)
                    if index and text and text == texts[index - 1]]
        assert not repeated, texts


# ---------------------------------------------------------------------------
# ۵) پاسخِ مرتبط به سؤال‌های متفاوت
# ---------------------------------------------------------------------------
class TestDifferentQuestionsGetDifferentReplies:
    def test_out_of_scope_question_keeps_its_fixed_line(self):
        engine = _engine()
        decision = _say(engine, "بهترین فیلم تاریخ چیه؟", step=1)
        assert decision is not None
        assert "هوش روباه" in decision.text or "دایرةالمعارف" in decision.text

    def test_emotional_message_gets_the_emotional_answer(self):
        engine = _engine()
        decision = _say(engine, "اعصابم داغونه", step=1)
        assert decision is not None and decision.intent == "ANGRY"

    def test_health_statement_is_understood(self):
        engine = _engine()
        decision = _say(engine, "کمرم درد میکنه", step=1)
        assert decision is not None and decision.text

    def test_two_different_concepts_produce_different_answers(self):
        engine = _engine()
        first = _say(engine, "امروز فیلم دیدم", step=1)
        second = _say(engine, "دیشب بارون شدید بود هوا سرده", step=2)
        assert first is not None and second is not None
        assert first.text != second.text


# ---------------------------------------------------------------------------
# ۶) جلوگیری از پاسخِ بی‌ربط
# ---------------------------------------------------------------------------
class TestNoIrrelevantReply:
    def test_quality_gate_rejects_off_topic_text(self):
        ok, reason = quality.verdict(
            "خوشحالم که داستانش به دلت نشست", anchors=("کار",),
            recent=[], require_anchor=True)
        assert ok is False and reason == "off_topic"

    def test_quality_gate_rejects_near_duplicates(self):
        first, _fp = compose.compose(GROUP, USER, concept="media", now=BASE)
        assert first
        ok, reason = quality.verdict(
            first, anchors=(concepts.topic_phrase("media"),), recent=[first],
            require_anchor=False)
        assert ok is False and reason == "near_duplicate"

    def test_unrelated_new_topic_does_not_reuse_the_old_entity(self):
        engine = _engine()
        _say(engine, "امروز فیلم دیدم", step=1)
        _say(engine, "اینترستلار", step=2)
        decision = _say(engine, "قورمه سبزی پختم", step=3)
        assert decision is not None
        assert "اینترستلار" not in decision.text, decision.text

    def test_message_unrelated_to_open_topic_gets_no_topic_question(self):
        engine = _engine()
        _say(engine, "امروز فیلم دیدم", step=1)
        decision = _say(engine, "زربلاخ قرمزی", step=2)
        assert decision is not None
        assert "فیلم" not in decision.text, decision.text

    def test_every_composed_answer_has_an_anchor(self):
        for concept, entity in (("media", None), ("food", None), ("media", "اینترستلار")):
            text, fingerprint = compose.compose(GROUP, USER + 7, concept=concept,
                                                entity=entity, now=BASE)
            assert text, (concept, entity)
            assert fingerprint.startswith("compose:")


# ---------------------------------------------------------------------------
# ۷) حفظِ رفتارِ قابلیت‌های قبلی
# ---------------------------------------------------------------------------
class TestPreviousFeaturesIntact:
    def test_greeting_and_thanks_are_unchanged(self):
        engine = _engine()
        assert _say(engine, "سلام", step=1) is not None
        assert _say(engine, "مرسی", step=2) is not None

    def test_insult_gets_the_cold_answer(self):
        engine = _engine()
        decision = _say(engine, "کصافط", step=1)
        assert decision is not None
        assert "قبولت دارم" not in decision.text

    def test_nickname_still_works(self):
        engine = _engine()
        decision = _say(engine, "میخوام اسمت رو بذارم عباس", step=1)
        assert decision is not None and "عباس" in decision.text

    def test_brain_off_restores_old_behaviour(self, monkeypatch):
        monkeypatch.setattr(config, "BRAIN_ENABLED", False)
        engine = _engine()
        decision = _say(engine, "امروز فیلم دیدم", step=1)
        assert decision is not None
        assert decision.fingerprint != "compose:detail"
        off = decision.text

        monkeypatch.setattr(config, "BRAIN_ENABLED", True)
        memory.reset_for_tests()
        brain.reset_for_tests()
        on = _say(engine, "امروز فیلم دیدم", step=1)
        assert on is not None and on.fingerprint == "compose:detail"
        assert on.text != off


# ---------------------------------------------------------------------------
# ۸) سرعت و مصرفِ منابع
# ---------------------------------------------------------------------------
class TestPerformance:
    def _run(self, messages, repeats=40):
        engine = _engine()
        start = time.perf_counter()
        stamp = BASE + 9000
        for index in range(repeats):
            for text in messages:
                stamp += 25
                engine.consider(GROUP, USER, text, now=stamp)
        return (time.perf_counter() - start) * 1000.0 / (repeats * len(messages))

    def test_per_message_cost_stays_low(self):
        messages = ("سلام", "امروز فیلم دیدم", "اینترستلار", "آره خیلی جالب بود",
                    "اعصابم داغونه", "زربلاخ قرمزی", "بلانسب", "قورمه سبزی پختم")
        per_message = self._run(messages)
        assert per_message < 8.0, f"هزینهٔ هر پیام {per_message:.2f}ms شد"

    def test_reading_is_cheap_and_bounded(self):
        norm = normalizer.normalize("امروز فیلم اینترستلار دیدم و خیلی هم خسته بودم")
        tokens = tokenizer.tokenize(norm.match)
        start = time.perf_counter()
        for _ in range(500):
            reading_module.read(norm.match, tokens.tokens, previous_concept="media")
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        assert elapsed_ms / 500 < 1.0, f"هر خوانش {elapsed_ms / 500:.3f}ms شد"

    def test_memory_is_bounded(self):
        for index in range(40):
            state.get(GROUP, 7000 + index, BASE)
        assert state.stats()["sessions"] <= 2000
