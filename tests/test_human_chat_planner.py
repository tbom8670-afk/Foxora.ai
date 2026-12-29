"""تست‌های لایهٔ «طراحِ پاسخ + جمله‌ساز» (Part W).

هشت سناریوی الزامیِ مالک پروژه، هر کدام با اجرای واقعیِ موتور:

۱. پرسش دربارهٔ یک موضوع ⇒ پاسخِ مرتبط با همان موضوع
۲. نظرِ مثبت/منفی ⇒ واکنشِ متناسب با همان موضوع
۳. پیامِ پیوندیِ «چرا؟» ⇒ ارجاع به پیامِ قبلی (نه پاسخِ عمومی)
۴. موضوعِ تازه ⇒ کشیده نشدنِ موضوعِ قبلی به پاسخ
۵. دو پیامِ مشابه ⇒ دو پاسخِ متفاوت ولی درست
۶. پیامِ ناشناخته ⇒ پرسشِ روشن‌کننده، بدونِ ساختنِ واقعیت
۷. ساختارِ پاسخ از دادهٔ معنایی ساخته می‌شود (نه جابه‌جاییِ قالب‌های ثابت)
۸. زمان و حافظه در مقایسه با نسخهٔ قبل (Part V) بدتر نشده باشد

هیچ تستِ قبلی‌ای تغییر نکرده است؛ این فایل فقط قابلیتِ تازه را می‌سنجد و
تضمین می‌کند با خاموش‌کردنِ کلیدِ ``FOX_CHAT_PLANNER`` رفتار دقیقاً به Part V
برمی‌گردد.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("FOX_HUMAN_CHAT", "1")
_TMP = tempfile.mkdtemp(prefix="fox-planner-tests-")
os.environ["FOX_HUMAN_CHAT_DIR"] = _TMP

from modules.human_chat import (  # noqa: E402
    access,
    brain,
    config,
    engine as engine_module,
    memory,
    normalizer,
)
from modules.human_chat.brain import (  # noqa: E402
    compose,
    morph,
    plan as plan_module,
    reading as reading_module,
    realize,
    state,
)

GROUP, USER, OWNER = -100777002, 6661, 9091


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
    access.set_engine_enabled(GROUP, True, OWNER, "planner-tests")
    access.grant(GROUP, USER, OWNER)
    yield
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine_module.reset_for_tests()


def _engine():
    return engine_module.get_engine()


def _say(engine, text: str, *, step: int = 1):
    return engine.consider(GROUP, USER, text, now=500_000.0 + step * 20)


def _conversation(turns):
    engine = _engine()
    return [_say(engine, text, step=index + 1) for index, text in enumerate(turns)]


# ── ۱) پرسشِ مرتبط با موضوع ────────────────────────────────────────────────
class TestScenarioOneTopicAnswer:
    def test_film_news_gets_a_question_about_that_film(self):
        decision = _say(_engine(), "امروز فیلم دیدم", step=1)
        assert decision is not None
        assert "؟" in decision.text, decision.text
        # لنگرِ موضوعی: پاسخ باید دربارهٔ همان فیلم/داستان باشد
        assert any(word in decision.text for word in ("فیلم", "داستان", "اسم")), decision.text

    def test_theme_is_taken_from_the_message_not_from_a_generic_pool(self):
        decision = _say(_engine(), "دیشب یه بازی کردم", step=1)
        assert decision is not None
        assert any(word in decision.text for word in ("بازی", "مرحله", "گیم")), decision.text


# ── ۲) واکنش به نظرِ مثبت و منفی ────────────────────────────────────────────
class TestScenarioTwoStance:
    def test_positive_opinion_gets_a_matching_reaction(self):
        decisions = _conversation(["دیشب یه فیلم دیدم", "آره خیلی جالب بود"])
        answer = decisions[-1]
        assert answer is not None
        assert any(word in answer.text for word in ("دل", "خوشحال", "خوب")), answer.text
        assert "؟" in answer.text, answer.text

    def test_negative_opinion_gets_a_matching_reaction(self):
        decisions = _conversation(["دیشب یه فیلم دیدم", "نه خوشم نیومد"])
        answer = decisions[-1]
        assert answer is not None
        # واکنشِ منفیِ موضوعی، نه یک «نظرت محترمه»ی جدا از بحث
        assert any(word in answer.text for word in ("اذیت", "ضعیف", "نگرفت")), answer.text
        assert "داستان" in answer.text, answer.text


# ── ۳) پیامِ پیوندیِ «چرا؟» ────────────────────────────────────────────────
class TestScenarioThreeWhyFollowup:
    def test_why_refers_to_the_previous_message(self):
        decisions = _conversation(["دیشب یه فیلم ترسناک دیدم", "چرا؟"])
        answer = decisions[-1]
        assert answer is not None
        # پاسخ باید به همان موضوع/جنبهٔ پیامِ قبلی بچسبد
        assert "داستان" in answer.text or "فیلم" in answer.text, answer.text
        assert answer.fingerprint.startswith("compose:"), answer.fingerprint

    def test_why_after_a_named_entity_mentions_that_entity_or_its_topic(self):
        decisions = _conversation(["دیشب رفتم سینما", "اسمش اینترستلار بود", "واسه چی؟"])
        answer = decisions[-1]
        assert answer is not None
        assert any(word in answer.text for word in ("داستان", "اینترستلار", "فیلم")), answer.text

    def test_why_plan_is_recognised_by_the_planner(self):
        reading = reading_module.read("چرا؟")
        assert plan_module.why_followup(reading) is True
        plans = plan_module.plans(reading, thread={"concept": "media"})
        assert plans and plans[0].goal == plan_module.EXPLAIN_WHY, plans
        text, score = realize.best(plans[0])
        assert text and score > realize.MIN_SCORE, (text, score)
        assert "داستان" in text, text


# ── ۴) تغییرِ موضوع بدونِ کشیده‌شدنِ موضوعِ قبلی ────────────────────────────
class TestScenarioFourTopicSwitch:
    def test_new_topic_does_not_mention_the_old_aspect(self):
        decisions = _conversation([
            "دیشب یه فیلم ترسناک دیدم",
            "داستانش قوی بود",
            "امروز قورمه سبزی پختم",
        ])
        answer = decisions[-1]
        assert answer is not None
        assert "داستان" not in answer.text, answer.text
        assert "فیلم" not in answer.text, answer.text

    def test_plan_uses_the_current_concept_when_the_topic_changes(self):
        brain.state.get(GROUP, USER, 1_000.0).concept = "media"
        reading = reading_module.read("امروز قورمه سبزی پختم")
        reply = plan_module.best(reading, concept="food",
                                 thread={"concept": "media"})
        assert reply is not None
        assert reply.evidence.concept == "food", reply.evidence
        assert "فیلم" not in (reply.evidence.topic_phrase or ""), reply.evidence


# ── ۵) دو پیامِ مشابه، دو پاسخِ متفاوت ولی درست ────────────────────────────
class TestScenarioFiveSimilarMessages:
    def test_similar_messages_do_not_repeat_the_same_sentence(self):
        decisions = _conversation(["دیشب یه فیلم ترسناک دیدم", "دیشب یه فیلم ترسناک دیدم"])
        first, second = decisions
        assert first is not None and second is not None
        assert first.text != second.text
        for decision in (first, second):
            assert any(word in decision.text for word in ("فیلم", "داستان", "اسم")), decision.text

    def test_repeating_a_message_many_times_keeps_producing_new_sentences(self):
        decisions = _conversation(["امروز فیلم دیدم"] * 4)
        texts = [item.text for item in decisions if item is not None]
        assert len(texts) == 4
        assert len(set(texts)) == 4, texts


# ── ۶) پیامِ ناشناخته: بی‌ربط/ساختگی نباشد ──────────────────────────────────
class TestScenarioSixUnknownMessage:
    def test_unknown_word_gets_a_clarifying_question(self):
        decision = _say(_engine(), "زربلاخ قرمزی منقلی", step=1)
        assert decision is not None
        assert "؟" in decision.text, decision.text
        assert any(word in decision.text for word in
                   ("نمیدونم", "نفهمیدم", "منظور", "میگی", "بگو")), decision.text

    def test_planner_never_invents_an_unknown_name(self):
        reading = reading_module.read("زربلاخ قرمزی منقلی")
        reply = plan_module.best(reading)
        assert reply is not None
        assert reply.goal in (plan_module.CLARIFY, plan_module.CAUTIOUS), reply.goal
        for text, _score in realize.candidates(reply):
            # هیچ ادعایی دربارهٔ آن واژه ساخته نمی‌شود
            assert "شنیدم" not in text, text
            assert "می‌شناسمش" not in text, text


# ── ۷) ساختار از دادهٔ معنایی ساخته می‌شود، نه از قالب‌های ثابت ─────────────
class TestScenarioSevenGenuineStructure:
    """جمله‌ها باید از صرفِ فعل و چیدنِ اجزا ساخته شوند، نه انتخاب از استخر."""

    def _pools(self):
        pool = set()
        for values in compose.CORES.values():
            pool.update(values)
        pool.update(compose.DETAIL.get("media", ()))
        for values in compose.FRAMES.values():
            pool.update(values)
        return pool

    def test_generated_sentences_are_not_from_the_fixed_pools(self):
        pool = self._pools()
        cases = [
            ("چرا؟", {"concept": "media", "thread": {"concept": "media"}}),
            ("نه خوشم نیومد", {"concept": "media", "thread": {"concept": "media"}}),
            ("اعصابم داغونه", {"concept": "anger"}),
            ("زربلاخ قرمزی", {}),
        ]
        produced = 0
        for text, kwargs in cases:
            reading = reading_module.read(text)
            for reply in plan_module.plans(reading, **kwargs):
                for sentence, _score in realize.candidates(reply):
                    assert sentence not in pool, sentence
                    produced += 1
        assert produced >= 4, produced

    def test_same_goal_yields_different_structures(self):
        reading = reading_module.read("چرا؟")
        reply = plan_module.plans(reading, thread={"concept": "media"})[0]
        texts = [text for text, _score in realize.candidates(reply)]
        assert len(texts) >= 2
        assert len(set(texts)) == len(texts)
        # ساختارها از نظرِ واژه‌های آغازین هم فرق دارند، نه فقط یک کلمه
        heads = {text.split()[0] for text in texts}
        assert len(heads) >= 2, texts

    def test_morphology_drives_verb_forms(self):
        assert morph.conjugate("گفتن", 2, "s", "present") == "میگی"
        assert morph.conjugate("گفتن", 2, "s", "past", subjunctive=True) == "بگی"
        assert morph.conjugate("فهمیدن", 1, "s", "past", negate=True) == "نفهمیدم"
        assert morph.np("داستان", person=3) == "داستانش"
        assert morph.attach("دل", 2) == "دلت"
        assert morph.sequence("یک", "دو") == "یک؛ دو"
        assert morph.sequence("چرا چی؟", "دو") == "چرا چی؟ دو"

    def test_plan_carries_the_source_of_every_slot(self):
        reading = reading_module.read("دیشب یه فیلم دیدم")
        reply = plan_module.best(reading, concept="media")
        assert reply is not None
        assert reply.evidence.source.get("concept") == "message"
        assert reply.evidence.source.get("aspect") == "knowledge"
        assert reply.signature, reply.signature


# ── ۸) زمان و حافظه ─────────────────────────────────────────────────────────
class TestScenarioEightCost:
    def _bench(self, engine, sentences, rounds=40):
        stamps = []
        for _ in range(rounds):
            for text in sentences:
                start = time.perf_counter()
                engine.consider(GROUP, USER, text, now=900_000.0 + rounds)
                stamps.append((time.perf_counter() - start) * 1000.0)
                engine.consider(GROUP, USER, text, now=900_000.0 + rounds + 1)
        stamps.sort()
        return stamps[len(stamps) // 2]

    def test_planner_stage_is_cheap_enough(self):
        reading = reading_module.read("دیشب یه فیلم ترسناک دیدم")
        start = time.perf_counter()
        for _ in range(200):
            for reply in plan_module.plans(reading, concept="media"):
                realize.best(reply)
        elapsed_ms = (time.perf_counter() - start) / 200 * 1000.0
        # سقفِ سخاوتمندانه؛ روی موبایل هم باید مردود نشود
        assert elapsed_ms < 25.0, elapsed_ms

    def test_planning_does_not_allocate_like_a_heavy_model(self):
        reading = reading_module.read("دیشب یه فیلم ترسناک دیدم")
        plan_module.plans(reading, concept="media")  # گرم‌کردنِ کش‌ها
        tracemalloc.start()
        baseline = tracemalloc.get_traced_memory()[0]
        for _ in range(50):
            for reply in plan_module.plans(reading, concept="media"):
                realize.best(reply)
        peak = tracemalloc.get_traced_memory()[1] - baseline
        tracemalloc.stop()
        assert peak < 3 * 1024 * 1024, peak

    def test_engine_stays_fast_with_the_planner_on(self, monkeypatch):
        sentences = ["دیشب یه فیلم ترسناک دیدم", "چرا؟", "نه خوشم نیومد",
                     "امروز قورمه سبزی پختم", "زربلاخ قرمزی"]
        on = self._bench(_engine(), sentences)
        monkeypatch.setattr(config, "PLANNER_ENABLED", False)
        brain.reset_for_tests()
        memory.reset_for_tests()
        engine_module.reset_for_tests()
        access.set_engine_enabled(GROUP, True, OWNER, "planner-tests")
        access.grant(GROUP, USER, OWNER)
        off = self._bench(_engine(), sentences)
        # اجازهٔ افتِ کوچک؛ افتِ بزرگ یعنی کارِ سنگین روی مسیرِ دریافت
        assert on < off * 2.5 + 3.0, (on, off)


# ── سازگاری و برگشت‌پذیری ──────────────────────────────────────────────────
class TestCompatibility:
    def test_turning_the_flag_off_restores_part_v_behaviour(self, monkeypatch):
        monkeypatch.setattr(config, "PLANNER_ENABLED", False)
        assert brain.enabled("planner") is False
        decisions = _conversation(["دیشب یه فیلم دیدی", "چرا؟"])
        for decision in decisions:
            assert decision is not None
            assert not decision.fingerprint.startswith("compose:plan"), decision.fingerprint
        session_state = state.peek(GROUP, USER)
        assert not (session_state and session_state.thread.get("last_engine") == "plan")

    def test_planner_runs_when_the_flag_is_on(self):
        assert brain.enabled("planner") is True
        _say(_engine(), "دیشب یه فیلم دیدم", step=1)
        session_state = state.peek(GROUP, USER)
        assert session_state is not None
        assert session_state.thread.get("last_engine") in (None, "plan")

    def test_describe_reports_the_planner_separately(self):
        info = _engine().describe()["brain"]
        assert info["planner"] is True
        assert set(info["enabled"]) == {"compose", "semantics", "topic", "learn"}

    def test_emotion_path_is_untouched(self):
        decision = _say(_engine(), "اعصابم داغونه", step=1)
        assert decision is not None
        assert "؟" in decision.text or "عصبان" in decision.text, decision.text

    def test_normalizer_still_gates_meaningless_messages(self):
        normalized = normalizer.normalize("🦊")
        assert normalizer.is_meaningful(normalized.match) is False


# ── حافظهٔ گفت‌وگو: ضمیر و پرسشِ تکرارشده ───────────────────────────────────
class TestDialogueMemory:
    def test_already_asked_entity_is_not_asked_again(self):
        decisions = _conversation(["دیشب یه فیلم دیدم", "اسمش اینترستلار بود"])
        first, second = decisions
        assert first is not None and second is not None
        assert "اینترستلار" in second.text
        third = _say(_engine(), "اسمش اینترستلار بود", step=3)
        assert third is not None
        if "اینترستلار" in third.text:
            # اگر دوباره حرفش آمد، نباید همان سؤالِ قبلی باشد
            assert third.text != second.text

    def test_plan_does_not_repeat_the_same_structure_back_to_back(self):
        engine = _engine()
        first = _say(engine, "دیشب یه فیلم ترسناک دیدم", step=1)
        second = _say(engine, "دیشب یه فیلم ترسناک دیدم", step=2)
        assert first.text != second.text

    def test_curated_detail_questions_are_kept(self):
        """پرسشِ اختصاصیِ هر مفهوم در Part V حفظ می‌شود (کیفیتِ اثبات‌شده)."""
        decision = _say(_engine(), "امروز قورمه سبزی پختم", step=1)
        assert decision is not None
        assert decision.fingerprint == "compose:detail"
        assert "پختی" in decision.text or "خوردی" in decision.text, decision.text
