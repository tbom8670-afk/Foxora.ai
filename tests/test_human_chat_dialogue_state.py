"""تست‌های Part X: وضعیتِ مکالمه، کنشِ گفتاری، تعهدها و پرهیز از حلقه.

هشت سناریوی الزامیِ مالک پروژه، هر کدام با اجرای واقعیِ موتور:

۱. روباه «یه چیزی می‌خوام بهت بگم» می‌گوید، کاربر «بگو» ⇒ روباه محتوای خودش را می‌گوید
۲. روباه «می‌خوای برات داستان تعریف کنم؟»، کاربر «آره» ⇒ داستان شروع می‌شود
۳. «می‌خوام فیلم ببینم» ⇒ روباه دربارهٔ فیلمِ دیده‌نشده سؤال نمی‌کند
۴. «فیلم رو دیدم» ⇒ روباه می‌تواند دربارهٔ تجربهٔ تماشا بپرسد
۵. «دومی» ⇒ به گزینه‌های پیامِ قبلیِ روباه ارجاع داده می‌شود
۶. «بگو» بدونِ هیچ تعهدِ باز ⇒ پرسشِ روشن‌کننده، بدونِ محتوای خیالی
۷. موضوع‌های پشتِ‌سرِهم ⇒ موضوعِ قبلی وارد پاسخِ موضوعِ تازه نمی‌شود
۸. کاربر سؤالی را جواب داده ⇒ روباه همان سؤال را دوباره نمی‌پرسد

به‌علاوه: کنش‌های گفتاری، جداسازیِ کاربران، پایداری پس از ری‌استارت، انقضای
تعهد، سقفِ حافظه، خاموش‌کردنِ کاملِ لایه و هزینهٔ پردازش.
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
    generation,
    memory,
    normalizer,
    tokenizer,
)
from modules.human_chat.brain import (  # noqa: E402
    dialogue,
    offers,
    plan as plan_module,
    reading as reading_module,
)

GROUP, USER, OTHER, OWNER = -100777003, 6671, 6672, 9092
_BASE = 950_000.0


@pytest.fixture(autouse=True)
def _clean():
    for name in ("human_chat_learned.json", "human_chat_dialogue.json"):
        try:
            (Path(_TMP) / name).unlink()
        except OSError:
            pass
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine_module.reset_for_tests()
    access.set_engine_enabled(GROUP, True, OWNER, "dialogue-tests")
    access.grant(GROUP, USER, OWNER)
    access.grant(GROUP, OTHER, OWNER)
    yield
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine_module.reset_for_tests()


def _engine():
    return engine_module.get_engine()


def _say(engine, text, *, step, user=USER):
    return engine.consider(GROUP, user, text, now=_BASE + step * 10)


def _bot_says(text, *, step, user=USER):
    """جملهٔ روباه را همان‌طور ثبت کن که موتور ثبت می‌کند."""
    return dialogue.remember_reply(GROUP, user, text=text, fingerprint="seed",
                                   now=_BASE + step * 10)


def _read(text):
    return reading_module.read(text)


# ── ۱) قولِ روباه و «بگو» ──────────────────────────────────────────────────
class TestScenarioOnePromise:
    def test_promise_then_boGo_is_fulfilled(self):
        engine = _engine()
        _bot_says("خب دیگه، نوبتِ منم هست یه چیزی بگم؟ 😄", step=1)
        decision = _say(engine, "بگو", step=2)
        assert decision is not None
        assert decision.fingerprint.startswith("offer:"), decision.fingerprint
        # محتوای واقعی (از بانکِ محلی) و نه «بگو ببینم»
        assert "بگو ببینم" not in decision.text
        assert len(decision.text) > 25

    def test_promise_then_boGo_through_the_real_engine(self, monkeypatch):
        """همان سناریو، ولی با جملهٔ واقعیِ خودِ موتور (مسیرِ friendly)."""
        monkeypatch.setattr(generation, "FRIENDLY_FALLBACKS",
                            ("خب دیگه، نوبتِ منم هست یه چیزی بگم؟ 😄",))
        monkeypatch.setattr(generation, "FRIENDLY_QUESTIONS", ("",))
        engine = _engine()
        first = _say(engine, "حرفات قشنگ بود", step=1)
        assert first is not None and "چیزی بگم" in first.text
        talk = dialogue.peek(GROUP, USER)
        assert [item.kind for item in talk.open_commitments()] == ["say"]
        second = _say(engine, "بگو", step=2)
        assert second is not None
        assert second.fingerprint.startswith("offer:"), second.fingerprint

    def test_promise_statement_then_boGo(self):
        engine = _engine()
        _bot_says("راستش یه حرفی دارم که می‌خوام بهت بگم", step=1)
        decision = _say(engine, "بگو", step=2)
        assert decision is not None
        assert decision.fingerprint.startswith("offer:")
        assert "بگو ببینم" not in decision.text

    def test_the_promise_is_closed_after_fulfilment(self):
        engine = _engine()
        _bot_says("خب دیگه، نوبتِ منم هست یه چیزی بگم؟ 😄", step=1)
        _say(engine, "بگو", step=2)
        talk = dialogue.peek(GROUP, USER)
        assert talk.open_commitments() == ()
        # «بگو»ی دوم نباید همان محتوا را تکرار کند
        again = _say(engine, "بگو", step=3)
        assert again is not None
        assert again.fingerprint != "offer:say"


# ── ۲) پیشنهادِ داستان و «آره» ─────────────────────────────────────────────
class TestScenarioTwoStoryOffer:
    def test_story_request_gets_an_offer_then_the_story(self):
        engine = _engine()
        offer = _say(engine, "داستان بگو", step=1)
        assert offer is not None and "؟" in offer.text
        assert offer.fingerprint == "dialogue:offer"
        story = _say(engine, "آره", step=2)
        assert story is not None
        assert story.fingerprint == "offer:story"
        # سه جملهٔ داستان، نه یک بریدهٔ کوتاه
        assert story.text.count(".") >= 2, story.text

    def test_story_offer_from_the_bot_side_then_agree(self):
        engine = _engine()
        _bot_says("می‌خوای برات یه داستانِ کوتاه تعریف کنم؟", step=1)
        story = _say(engine, "آره", step=2)
        assert story is not None and story.fingerprint == "offer:story"

    def test_two_stories_are_not_identical(self):
        first = offers.story()
        second = offers.story()
        assert first != second

    def test_joke_request_is_not_stolen_by_the_dialogue_layer(self):
        engine = _engine()
        decision = _say(engine, "جوک بگو", step=1)
        assert decision is not None
        assert decision.intent == "JOKE_REQUEST", decision.intent


# ── ۳ و ۴) فازِ زمانیِ موضوع ───────────────────────────────────────────────
class TestScenarioThreeAndFourPhase:
    PAST_QUESTIONS = ("چطور بود", "دیدی", "خوردی", "رفتی", "گوش دادی",
                      "اسمش چی بود", "چه فیلمی دیدی")

    def test_wanting_to_watch_is_not_treated_as_watched(self):
        engine = _engine()
        decision = _say(engine, "می‌خوام فیلم ببینم", step=1)
        assert decision is not None
        for marker in self.PAST_QUESTIONS:
            assert marker not in decision.text, decision.text
        assert decision.fingerprint == "compose:ask_plan", decision.fingerprint

    def test_watching_now_is_understood(self):
        engine = _engine()
        decision = _say(engine, "دارم فیلم می‌بینم", step=1)
        assert decision is not None
        assert decision.fingerprint == "compose:ask_ongoing", decision.fingerprint
        for marker in self.PAST_QUESTIONS:
            assert marker not in decision.text, decision.text

    def test_watched_can_be_asked_about(self):
        engine = _engine()
        decision = _say(engine, "فیلم رو دیدم", step=1)
        assert decision is not None
        assert "؟" in decision.text
        assert decision.fingerprint == "compose:detail", decision.fingerprint

    def test_phases_are_detected_by_the_reader(self):
        assert _read("می‌خوام فیلم ببینم").phase == reading_module.PHASE_INTENT
        assert _read("دارم فیلم می‌بینم").phase == reading_module.PHASE_ONGOING
        assert _read("فیلم رو دیدم").phase == reading_module.PHASE_DONE
        assert _read("فیلم خوب بود").phase == reading_module.PHASE_REPORT

    def test_plan_for_intent_asks_about_the_plan(self):
        reply = plan_module.best(_read("می‌خوام فیلم ببینم"), concept="media")
        assert reply is not None and reply.goal == plan_module.ASK_PLAN
        assert "فیلم" in (reply.evidence.noun or "")


# ── ۵) ارجاع به گزینه‌های قبلی ─────────────────────────────────────────────
class TestScenarioFiveChoice:
    def test_second_option_is_resolved(self):
        engine = _engine()
        _bot_says("۱) فیلم ترسناک ۲) فیلم کمدی", step=1)
        _bot_says("به نظرت کدوم بهتره؟", step=2)
        decision = _say(engine, "دومی", step=3)
        assert decision is not None
        assert "کمدی" in decision.text, decision.text
        assert decision.fingerprint == "dialogue:choice"

    def test_options_are_stored_on_the_state(self):
        _bot_says("۱) چای ۲) قهوه", step=1)
        talk = dialogue.peek(GROUP, USER)
        assert talk.options == ("چای", "قهوه")

    def test_unknown_option_does_not_invent_anything(self):
        engine = _engine()
        _bot_says("یه سؤال دارم", step=1)  # هیچ گزینه‌ای ثبت نشده
        decision = _say(engine, "دومی", step=2)
        assert decision is not None
        # هیچ محتوایی از خودش نمی‌سازد؛ یا پرسش است یا واکنشِ کوتاه
        assert "کمدی" not in decision.text and "ترسناک" not in decision.text


# ── ۶) «بگو» بدونِ هیچ زمینه‌ای ────────────────────────────────────────────
class TestScenarioSixEmptyContext:
    def test_boGo_without_a_promise_asks_instead_of_inventing(self):
        engine = _engine()
        decision = _say(engine, "بگو", step=1)
        assert decision is not None
        assert decision.fingerprint == "dialogue:ask-topic", decision.fingerprint
        assert "؟" in decision.text
        # هیچ ادعا/محتوای ساختگی
        assert "دانستنی" not in decision.text
        assert len(decision.text) < 60

    def test_boGo_does_not_bounce_the_request_back(self):
        engine = _engine()
        decision = _say(engine, "بگو", step=1)
        assert "بگو ببینم" not in decision.text


# ── ۷) موضوع‌های پشتِ‌سرِهم ────────────────────────────────────────────────
class TestScenarioSevenTopicSwitch:
    def test_old_topic_does_not_leak_into_the_new_one(self):
        engine = _engine()
        _say(engine, "دیشب یه فیلم ترسناک دیدم", step=1)
        _say(engine, "داستانش قوی بود", step=2)
        decision = _say(engine, "امروز قورمه سبزی پختم", step=3)
        assert decision is not None
        for marker in ("داستان", "فیلم", "سینما"):
            assert marker not in decision.text, decision.text

    def test_topic_is_tracked_per_turn(self):
        engine = _engine()
        _say(engine, "دیشب یه فیلم ترسناک دیدم", step=1)
        talk = dialogue.peek(GROUP, USER)
        assert talk.topic.get("concept") == "media"
        _say(engine, "امروز قورمه سبزی پختم", step=2)
        assert talk.topic.get("concept") == "food"


# ── ۸) سؤالِ پاسخ‌داده‌شده دوباره پرسیده نشود ─────────────────────────────
class TestScenarioEightNoRepeatQuestion:
    def test_the_same_question_is_not_asked_again(self):
        engine = _engine()
        first = _say(engine, "امروز فیلم دیدم", step=1)
        assert first is not None
        asked = dialogue.peek(GROUP, USER).asked[-1]
        assert asked, "پرسشِ روباه باید ثبت شود"
        # پاسخِ مبهم («نمیدونم») نباید همان پرسش را دوباره بیاورد
        second = _say(engine, "نمیدونم", step=2)
        third = _say(engine, "نمیدونم", step=3)
        for decision in (second, third):
            assert decision is not None
            fingerprint = dialogue.qprint(decision.text)
            assert fingerprint != asked, decision.text

    def test_check_rejects_a_repeated_question(self):
        talk = dialogue.get(GROUP, USER, _BASE)
        dialogue.remember_reply(GROUP, USER, text="چه فیلمی دیدی؟",
                                now=_BASE + 1)
        ok, reason = dialogue.check(talk, "دربارهٔ فیلم، چه فیلمی دیدی؟")
        assert ok is False and reason in ("question_repeated", "already_answered")

    def test_check_rejects_the_identical_reply(self):
        talk = dialogue.get(GROUP, USER, _BASE)
        dialogue.remember_reply(GROUP, USER, text="داستانش چطور بود؟",
                                now=_BASE + 1)
        ok, reason = dialogue.check(talk, "داستانش چطور بود؟")
        assert ok is False and reason in ("repeat_last_bot", "same_fingerprint",
                                          "question_repeated")

    def test_answered_question_is_remembered(self):
        engine = _engine()
        _bot_says("اسمش چی بود؟", step=1)
        _say(engine, "اینترستلار بود", step=2)
        talk = dialogue.peek(GROUP, USER)
        assert talk.answered, "پاسخِ کاربر باید ثبت شود"

    def test_sanitize_drops_a_repeated_trailing_question(self):
        talk = dialogue.get(GROUP, USER, _BASE)
        dialogue.remember_reply(GROUP, USER, text="دوست داری دربارهٔ چی حرف بزنیم؟",
                                now=_BASE + 1)
        dialogue.observe(GROUP, USER, text="نمی‌دونم", now=_BASE + 2)
        cleaned, reason = dialogue.sanitize(
            talk, "باشه، فهمیدم 🦊 دوست داری دربارهٔ چی حرف بزنیم؟")
        assert reason == "dropped_question"
        assert "دوست داری" not in cleaned


# ── کنش‌های گفتاری ─────────────────────────────────────────────────────────
class TestDialogueActs:
    def test_all_required_acts_are_recognised(self):
        cases = {
            "چرا این‌طوری شد؟": dialogue.QUESTION,
            "رفتم باشگاه": dialogue.STATEMENT,
            "بگو": dialogue.COMMAND,
            "بعدش چی؟": dialogue.CONTINUE,
            "آره": dialogue.AGREE,
            "نه": dialogue.DISAGREE,
            "دومی": dialogue.CHOICE,
            "نه منظورم این بود که دیشب": dialogue.CORRECT,
            "منظورت چیه؟": dialogue.CLARIFY,
            "قول دادی ها": dialogue.PROMISE_REQUEST,
            "هوم...": dialogue.AMBIGUOUS,
        }
        for text, expected in cases.items():
            act = dialogue.act_of(text, _read(text), None)
            assert act == expected, (text, act, expected)

    def test_topic_shift_needs_state(self):
        talk = dialogue.get(GROUP, USER, _BASE)
        talk.topic = {"concept": "media"}
        act = dialogue.act_of("امروز قورمه سبزی پختم", _read("امروز قورمه سبزی پختم"),
                              talk)
        assert act == dialogue.TOPIC_SHIFT

    def test_emotion_is_not_confused_with_a_command(self):
        text = "اعصابم داغونه"
        assert dialogue.act_of(text, _read(text), None) == dialogue.EMOTION


# ── حافظه، سقف‌ها و جداسازی ────────────────────────────────────────────────
class TestStateHygiene:
    def test_users_are_isolated(self):
        engine = _engine()
        _bot_says("نوبتِ منم هست یه چیزی بگم؟", step=1, user=USER)
        mine = _say(engine, "بگو", step=2, user=USER)
        other = _say(engine, "بگو", step=3, user=OTHER)
        assert mine.fingerprint.startswith("offer:")
        assert other.fingerprint == "dialogue:ask-topic"

    def test_state_is_bounded(self):
        talk = dialogue.get(GROUP, USER, _BASE)
        for index in range(10):
            dialogue.remember_reply(GROUP, USER,
                                    text="نوبتِ منم هست یه چیزی بگم؟ %d" % index,
                                    now=_BASE + index)
        assert len(talk.commitments) <= 4
        assert len(talk.open_questions) <= 3
        assert len(talk.asked) <= 10

    def test_commitment_expires(self):
        engine = _engine()
        _bot_says("می‌خوای برات داستان تعریف کنم؟", step=1)
        late = engine.consider(GROUP, USER, "آره", now=_BASE + 10 * 40)
        assert late is not None
        assert late.fingerprint != "offer:story"

    def test_state_survives_a_restart(self):
        engine = _engine()
        _bot_says("می‌خوای برات داستان تعریف کنم؟", step=1)
        assert dialogue.persist_now(GROUP, USER) is True
        dialogue.reset_memory()          # RAM خالی، دیسک پر
        restored = dialogue.get(GROUP, USER, _BASE + 20)
        assert [item.kind for item in restored.open_commitments()] == ["story"]
        story = engine.consider(GROUP, USER, "آره", now=_BASE + 30)
        assert story is not None and story.fingerprint == "offer:story"

    def test_stale_conversation_is_dropped(self):
        engine = _engine()
        _bot_says("نوبتِ منم هست یه چیزی بگم؟", step=1)
        later = engine.consider(GROUP, USER, "بگو", now=_BASE + 10 * 1000)
        assert later is not None
        assert later.fingerprint != "offer:say"


# ── کنترلِ کیفیت و خاموش‌کردنِ لایه ────────────────────────────────────────
class TestQualityAndFlags:
    def test_previous_features_are_untouched_when_dialogue_is_off(self, monkeypatch):
        monkeypatch.setattr(config, "DIALOGUE_ENABLED", False)
        assert brain.enabled("dialogue") is False
        engine = _engine()
        decision = _say(engine, "دیشب یه فیلم دیدم", step=1)
        assert decision is not None
        assert not decision.fingerprint.startswith("dialogue"), decision.fingerprint
        assert dialogue.peek(GROUP, USER) is None

    def test_describe_reports_the_dialogue_layer(self):
        info = _engine().describe()["brain"]
        assert info["dialogue"] is True
        assert set(info["enabled"]) == {"compose", "semantics", "topic", "learn"}

    def test_history_and_counts_are_available(self):
        engine = _engine()
        _say(engine, "دیشب یه فیلم دیدم", step=1)
        info = dialogue.describe(GROUP, USER)
        assert info["last_user_act"] in dialogue.ACTS
        assert info["turns"] >= 1
        stats = dialogue.stats()
        assert stats["sessions"] >= 1

    def test_no_fabricated_fact_is_produced(self):
        engine = _engine()
        decision = _say(engine, "زربلاخ قرمزی منقلی", step=1)
        assert decision is not None
        assert "زربلاخ" in decision.text or "؟" in decision.text


# ── هزینهٔ پردازش ──────────────────────────────────────────────────────────
class TestCost:
    def test_dialogue_step_is_cheap(self):
        engine = _engine()
        reading = _read("دیشب یه فیلم ترسناک دیدم")
        start = time.perf_counter()
        for index in range(300):
            dialogue.act_of("دیشب یه فیلم ترسناک دیدم", reading,
                            dialogue.get(GROUP, USER, _BASE + index))
        elapsed_ms = (time.perf_counter() - start) / 300 * 1000
        assert elapsed_ms < 1.0, elapsed_ms

    def test_engine_turn_cost_stays_close(self, monkeypatch):
        engine = _engine()
        sentences = ("دیشب یه فیلم ترسناک دیدم", "بگو", "آره", "دومی",
                     "می‌خوام فیلم ببینم")
        start = time.perf_counter()
        step = 0
        for _ in range(40):
            for text in sentences:
                step += 1
                engine.consider(GROUP, USER, text, now=_BASE + step * 10)
        with_layer = (time.perf_counter() - start) / (40 * len(sentences)) * 1000

        monkeypatch.setattr(config, "DIALOGUE_ENABLED", False)
        memory.reset_for_tests()
        brain.reset_for_tests()
        engine_module.reset_for_tests()
        access.set_engine_enabled(GROUP, True, OWNER, "dialogue-tests")
        access.grant(GROUP, USER, OWNER)
        engine = _engine()
        start = time.perf_counter()
        step = 0
        for _ in range(40):
            for text in sentences:
                step += 1
                engine.consider(GROUP, USER, text, now=_BASE + step * 10)
        without = (time.perf_counter() - start) / (40 * len(sentences)) * 1000
        assert with_layer < without * 2.0 + 2.0, (with_layer, without)
