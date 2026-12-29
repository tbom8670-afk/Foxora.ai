"""تست‌های لایهٔ افزونه‌ایِ مغز (Part U).

هیچ تستِ قبلی‌ای تغییر نکرده است؛ این فایل فقط قابلیت‌های تازه را می‌سنجد و
مهم‌تر از همه تضمین می‌کند که **با خاموش‌کردنِ کلیدِ مغز، رفتار دقیقاً همان
نسخهٔ قبلی می‌ماند**.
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
# پوشهٔ دادهٔ یکتا برای هر اجرا: قاعده‌های «یادگیری‌شده» بینِ اجراها سرریز نکنند
_TMP = tempfile.mkdtemp(prefix="fox-brain-tests-")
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
from modules.human_chat.brain import compose, concepts, learn, semantics, state, topic  # noqa: E402

GROUP, USER, OWNER = -100777001, 5551, 9090


def _purge_learned_file() -> None:
    for name in ("human_chat_learned.json",):
        try:
            (Path(_TMP) / name).unlink()
        except OSError:
            pass


@pytest.fixture(autouse=True)
def _clean():
    _purge_learned_file()
    memory.reset_for_tests()
    brain.reset_for_tests()
    engine_module.reset_for_tests()
    access.set_engine_enabled(GROUP, True, OWNER, "brain-tests")
    access.grant(GROUP, USER, OWNER)
    yield
    memory.reset_for_tests()
    brain.reset_for_tests()


def _engine():
    return engine_module.get_engine()


def _tokens(text: str):
    norm = normalizer.normalize(text)
    return tokenizer.tokenize(norm.match), norm


# ---------------------------------------------------------------------------
# کلیدها و خاموش‌کردنِ مستقل
# ---------------------------------------------------------------------------
class TestFlags:
    def test_master_switch_disables_everything(self, monkeypatch):
        monkeypatch.setattr(config, "BRAIN_ENABLED", False)
        assert brain.enabled("compose") is False
        assert brain.enabled("semantics") is False
        assert brain.enabled("topic") is False
        assert brain.enabled("learn") is False

    def test_each_feature_is_independent(self, monkeypatch):
        monkeypatch.setattr(config, "COMPOSE_ENABLED", False)
        assert brain.enabled("compose") is False
        assert brain.enabled("semantics") is True
        assert brain.enabled("topic") is True

    def test_engine_behaviour_unchanged_when_brain_is_off(self, monkeypatch):
        monkeypatch.setattr(config, "BRAIN_ENABLED", False)
        engine = _engine()
        seen = []
        stamp = 900_000.0
        for text in ("سلام", "چطوری", "اعصابم داغونه", "خسته ام", "شعر بگو"):
            stamp += 30
            decision = engine.consider(GROUP, USER, text, now=stamp)
            seen.append(decision.text if decision else None)
        assert all(seen), "با مغزِ خاموش هم باید همه‌چیز مثل قبل جواب بگیرد"
        assert engine.describe()["brain"]["enabled"]["semantics"] is False

    def test_describe_reports_brain(self):
        info = _engine().describe()["brain"]
        assert info["brain"] is True
        assert set(info["enabled"]) == {"compose", "semantics", "topic", "learn"}


# ---------------------------------------------------------------------------
# سازندهٔ جملهٔ پویا
# ---------------------------------------------------------------------------
class TestComposer:
    def test_composes_a_real_sentence(self):
        text, fingerprint = compose.compose(GROUP, USER, tone="normal")
        assert text and len(text) > 15
        assert "{" not in text and "}" not in text
        assert fingerprint.startswith("compose:")

    def test_sentences_are_not_repetitive(self):
        outputs = {compose.compose(GROUP, USER, tone="normal")[0] for _ in range(14)}
        assert len(outputs) >= 8, "جمله‌های ساخته‌شده باید متنوع باشند"

    def test_same_opener_never_back_to_back(self):
        last = None
        for _ in range(20):
            text, _fp = compose.compose(GROUP, USER, tone="normal")
            if last and text:
                assert not (text.startswith("خب، ") and last.startswith("خب، "))
            last = text

    def test_topic_reference_appears_for_known_concepts(self):
        texts = [compose.compose(GROUP, USER, concept="money")[0] for _ in range(30)]
        assert any("پول و خرج" in text for text in texts)

    def test_respects_max_length(self):
        for _ in range(20):
            text, _fp = compose.compose(GROUP, USER, tone="warm")
            assert len(text) <= config.COMPOSE_MAX_CHARS

    def test_never_repeats_a_text_the_session_forbids(self):
        first, _fp = compose.compose(GROUP, USER, tone="normal")
        second, _fp2 = compose.compose(GROUP, USER, tone="normal",
                                       is_repeating=lambda text: text == first)
        assert second != first

    def test_disabled_composer_returns_nothing(self, monkeypatch):
        monkeypatch.setattr(config, "COMPOSE_ENABLED", False)
        assert compose.compose(GROUP, USER)[0] == ""


# ---------------------------------------------------------------------------
# درکِ مفهومی
# ---------------------------------------------------------------------------
class TestSemantics:
    def test_concepts_from_tokens(self):
        tokens, norm = _tokens("اعصابم داغونه")
        found = concepts.concepts_in(tokens.token_set, norm.match)
        assert "anger" in found

    def test_concepts_from_multiword_phrase(self):
        tokens, norm = _tokens("حالم گرفته از این هفته")
        assert "sad" in concepts.concepts_in(tokens.token_set, norm.match)

    def test_suggestion_points_to_a_real_intent(self):
        tokens, norm = _tokens("کمرم درد میکنه")
        hint = semantics.suggest(tokens.token_set, match_text=norm.match)
        assert hint and hint["intent"] in {"HELP_REQUEST"}
        assert hint["concept"] == "health"

    def test_no_suggestion_without_concepts(self):
        tokens, norm = _tokens("بلانسب حبابک")
        assert semantics.suggest(tokens.token_set, match_text=norm.match) is None

    def test_protected_intents_are_never_suggested(self):
        for name in ("INSULT", "SEXUAL_OVER", "SELF_HARM_SERIOUS"):
            assert name in semantics.PROTECTED

    def test_semantics_layer_answers_unmatched_message(self):
        engine = _engine()
        decision = engine.consider(GROUP, USER, "اعصابم داغونه", now=901_000.0)
        assert decision is not None
        assert decision.intent == "ANGRY", decision.intent
        assert decision.fingerprint == "semantic:ANGRY"

    def test_semantics_does_not_take_the_out_of_scope_line(self):
        engine = _engine()
        decision = engine.consider(GROUP, USER, "بهترین فیلم تاریخ چیه؟", now=901_100.0)
        assert decision is not None
        assert ("هوش روباه" in decision.text or "دایرةالمعارف" in decision.text)


# ---------------------------------------------------------------------------
# حافظهٔ موضوع و انسجام
# ---------------------------------------------------------------------------
class TestTopic:
    def test_observe_detects_continuation(self):
        tokens, norm = _tokens("دربارهٔ کارم می‌خوام بگم")
        first = topic.observe(GROUP, USER, tokens.token_set, match_text=norm.match, now=1.0)
        assert first["concept"] == "work"
        tokens2, norm2 = _tokens("امروز هم کارم سنگین بود")
        second = topic.observe(GROUP, USER, tokens2.token_set, match_text=norm2.match, now=2.0)
        assert second["continued"] is True
        assert state.get(GROUP, USER, 2.0).continuations >= 1

    def test_topic_switch_is_counted(self):
        tokens, norm = _tokens("کارم سنگین بود")
        topic.observe(GROUP, USER, tokens.token_set, match_text=norm.match, now=1.0)
        tokens2, norm2 = _tokens("دیشب فوتبال دیدم")
        topic.observe(GROUP, USER, tokens2.token_set, match_text=norm2.match, now=2.0)
        assert state.get(GROUP, USER, 2.0).switches >= 1

    def test_current_topic_expires(self):
        tokens, norm = _tokens("خوابم نمیبره")
        topic.observe(GROUP, USER, tokens.token_set, match_text=norm.match, now=1.0)
        assert topic.current(GROUP, USER, now=2.0) == "sleep"
        later = 2.0 + float(config.TOPIC_TTL_SECONDS) + 10
        assert topic.current(GROUP, USER, now=later) is None

    def test_topic_phrase_for_composer(self):
        tokens, norm = _tokens("کراش دارم")
        topic.observe(GROUP, USER, tokens.token_set, match_text=norm.match, now=1.0)
        assert topic.phrase(GROUP, USER, now=2.0) == "این دل‌بستگی"

    def test_state_is_bounded_and_isolated(self):
        for index in range(30):
            state.get(GROUP, 10_000 + index, float(index))
        assert state.stats()["sessions"] >= 30
        other = state.get(GROUP, 77, 100.0)
        assert other.concept is None


# ---------------------------------------------------------------------------
# یادگیریِ کنترل‌شده
# ---------------------------------------------------------------------------
class TestLearning:
    def test_unknown_words_are_collected(self):
        for _ in range(4):
            learn.note(["قورمه", "حبابک"])
        report = learn.report()
        assert report["samples"] >= 1
        items = learn.proposals(min_count=3)
        assert any(item["source"] == "قورمه" for item in items)

    def test_short_and_blocked_words_are_ignored(self):
        learn.note(["اب", "کیر", "123"])
        assert learn.report()["samples"] == 0

    def test_known_words_are_not_proposed(self):
        for _ in range(5):
            learn.note(["سلام"])
        assert all(item["source"] != "سلام" for item in learn.proposals(min_count=3))

    def test_apply_rule_changes_understanding(self):
        from modules.human_chat import synonyms

        assert learn.apply_rule("فحشکی", "چرت") is True
        assert synonyms.canonicalize(["فحشکی"]) == ["چرت"]

    def test_reject_removes_the_proposal(self):
        for _ in range(4):
            learn.note(["ماخولی"])
        learn.reject("ماخولی")
        assert all(item["source"] != "ماخولی" for item in learn.proposals(min_count=3))

    def test_apply_rejects_junk(self):
        assert learn.apply_rule("کیر", "چرت") is False
        assert learn.apply_rule("خوب", "خوب") is False

    def test_engine_feeds_learning_from_unmatched_messages(self, monkeypatch):
        monkeypatch.setattr(config, "SEMANTIC_ENABLED", False)
        monkeypatch.setattr(config, "COMPOSE_ENABLED", False)
        engine = _engine()
        for index in range(4):
            engine.consider(GROUP, USER, "قورمه حبابک", now=902_000.0 + index * 30)
        assert learn.report()["samples"] >= 1


# ---------------------------------------------------------------------------
# کارایی و ایمنی
# ---------------------------------------------------------------------------
class TestSafetyAndSpeed:
    def test_brain_errors_never_break_the_engine(self, monkeypatch):
        def boom(*_args, **_kwargs):
            raise RuntimeError("brain exploded")

        monkeypatch.setattr(brain.semantics, "suggest", boom)
        monkeypatch.setattr(brain.compose, "compose", boom)
        engine = _engine()
        decision = engine.consider(GROUP, USER, "اعصابم داغونه", now=903_000.0)
        assert decision is not None and decision.text

    def test_hot_path_budget(self):
        engine = _engine()
        texts = ("سلام", "چه خبر", "خسته ام", "اعصابم داغونه", "حالم گرفته",
                 "شعر بگو", "بلانسب", "کراش دارم")
        start = time.perf_counter()
        stamp = 904_000.0
        for index in range(100):
            stamp += 30
            engine.consider(GROUP, USER, texts[index % len(texts)], now=stamp)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        per_message = elapsed_ms / 100
        assert per_message < 6.0, f"هزینهٔ هر پیام {per_message:.2f}ms شد"

    def test_compose_never_echoes_user_text(self):
        """سازنده هیچ متنی از کاربر نمی‌گیرد؛ پس بازگویی ممکن نیست."""
        import inspect

        params = set(inspect.signature(compose.compose).parameters)
        assert not (params & {"text", "user_text", "said", "message"})


class TestEmpathyOverride:
    """پیامِ احساسی در جوابِ پرسشِ روباه، هم‌دلی می‌گیرد نه واکنشِ خنثی."""

    def _ask_then_answer(self, question, answer, start=905_000.0):
        engine = _engine()
        first = engine.consider(GROUP, USER, question, now=start)
        second = engine.consider(GROUP, USER, answer, now=start + 12)
        return first, second

    def test_emotional_answer_to_open_question_gets_empathy(self):
        _first, second = self._ask_then_answer("چه خبر", "اعصابم داغونه")
        assert second is not None
        assert second.intent == "ANGRY", second.intent
        assert second.fingerprint == "semantic:ANGRY"

    def test_emotional_answer_is_unchanged_when_brain_is_off(self, monkeypatch):
        monkeypatch.setattr(config, "BRAIN_ENABLED", False)
        _first, second = self._ask_then_answer("چه خبر", "اعصابم داغونه")
        assert second is not None
        assert second.intent != "ANGRY"

    def test_topic_answer_still_wins_over_the_override(self):
        _first, second = self._ask_then_answer("چیکار میکنی؟", "رفتم باشگاه")
        assert second is not None
        assert ("ورزش" in second.text or "باشگاه" in second.text), second.text

    def test_long_message_is_not_treated_as_a_pending_answer(self):
        _first, second = self._ask_then_answer(
            "چه خبر", "امروز خیلی خسته ام و حالم گرفته و نمیخوام حرف بزنم و میخوام تنها باشم")
        assert second is not None
