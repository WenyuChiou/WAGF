"""Framework options that let two cases share one memory and reflection design
(2026-11-29): ``memory.display_order``, ``MemoryProvider.decision_memory``,
``LessonProblem.blocking`` and ``grounded_reflection_input``.

Defaults stay as before: every config without the new keys is unchanged."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import List

import pytest

from broker.components.cognitive.reflection import (
    LessonProblem,
    ReflectionEngine,
    grounded_reflection_input,
    run_checked_reflection,
)
from broker.components.context.builder import TieredContextBuilder
from broker.components.context.providers import MemoryProvider
from broker.components.memory.engines.humancentric import HumanCentricMemoryEngine
from broker.components.memory.engines.window import WindowMemoryEngine


# ---------------------------------------------------------------------------
# memory.display_order
# ---------------------------------------------------------------------------
def _item(content, importance, timestamp, **extra):
    item = {"content": content, "importance": importance, "timestamp": timestamp}
    item.update(extra)
    return item


# Engine order is NOT the salience order here: the first line has the lowest
# importance, the last the highest.
ENGINE_ORDER = [
    _item("low first", 0.10, 5),
    _item("  padded  ", 0.95, 1, final_score=0.9),
    _item("", 0.50, 2),
    {"content": "My reflection", "type": "reflection", "importance": 0.99, "timestamp": 9},
]


def test_salience_is_the_default_and_sorts_by_importance():
    out = TieredContextBuilder._format_memory(ENGINE_ORDER).split("\n")
    assert out == ["- My reflection", "- padded", "-", "- low first"]


def test_engine_order_prints_the_engine_sequence_unsorted():
    out = TieredContextBuilder._format_memory_engine_order(ENGINE_ORDER)
    assert out.split("\n") == ["- low first", "- padded", "-", "- My reflection"]


def test_engine_order_item_format_matches_the_base_formatter_item_for_item():
    # one item at a time, the two formatters print the same text
    for item in [_item("  x y  ", 0.1, 1), _item("", 0.1, 2), "plain string"]:
        assert (TieredContextBuilder._format_memory_engine_order([item])
                == TieredContextBuilder._format_memory([item]))
    assert TieredContextBuilder._format_memory_engine_order([]) == "No memories yet."


def _builder():
    return TieredContextBuilder(agents={}, hub=None, prompt_templates={"default": "{memory}"})


def test_format_for_context_engine_value_uses_engine_order_and_default_sorts():
    builder = _builder()
    engine = builder._format_memory_for_context({"memory_display_order": "engine"}, ENGINE_ORDER)
    assert engine.split("\n")[0] == "- low first"
    for ctx in ({}, {"memory_display_order": "salience"}):
        assert builder._format_memory_for_context(ctx, ENGINE_ORDER) == builder._format_memory(ENGINE_ORDER)


def test_engine_order_does_not_change_non_list_memory():
    builder = _builder()
    tiered = {"core": {"a": 1}, "semantic": ["s"], "episodic": ["e"]}
    assert (builder._format_memory_for_context({"memory_display_order": "engine"}, tiered)
            == builder._format_memory(tiered))


def test_chronological_order_preserves_items_and_puts_reflection_last():
    reflection = _item("My reflection", 0.99, 2, type="reflection", year=2018)
    memories = [
        _item("Year 2020: later", 0.9, 1, year=2020),
        "undated note",
        _item("Year 2019: older", 0.1, 3, year=2019),
        _item("Year 2019: same year", 0.3, 0, year=2019),
        {"content": "another undated note"},
        reflection,
    ]
    original = list(memories)
    text = _builder()._format_memory_for_context(
        {"memory_display_order": "chronological"}, memories
    )
    assert text.splitlines() == [
        "- Year 2019: older", "- Year 2019: same year", "- Year 2020: later",
        "- undated note", "- another undated note", "- My reflection",
    ]
    assert memories == original


@pytest.mark.parametrize("slot", [None, "separate"])
def test_chronological_order_with_the_humancentric_engine(slot):
    engine = HumanCentricMemoryEngine(window_size=5, top_k_significant=0, reflection_slot=slot)
    for content, extra in (("in 2020", {"year": 2020}), ("no year", {}), ("in 2019", {"year": 2019}),
                           ("My reflection", {"type": "reflection", "year": 2018})):
        engine.add_memory("A1", content, {"importance": 0.5, "emotion": "routine", "source": "personal", **extra})
    ctx = {}
    agent = _agent(memory_config={"display_order": "chronological"})
    MemoryProvider(engine).provide("A1", {"A1": agent}, ctx)
    assert _builder()._format_memory_for_context(ctx, ctx["memory"]).splitlines() == [
        "- in 2019", "- in 2020", "- no year", "- My reflection"]
    assert _builder()._format_memory_for_context(  # no year anywhere: the stored order
        {"memory_display_order": "chronological"}, ENGINE_ORDER
    ).splitlines() == ["- padded", "-", "- low first", "- My reflection"]
    # The default order asks the engine for nothing new.
    MemoryProvider(engine).provide("A1", {"A1": _agent()}, ctx)
    assert all(("year" in item) is (slot == "separate") for item in ctx["memory"] if item["content"] != "no year")


def test_chronological_order_refuses_an_engine_that_returns_plain_text():
    engine = WindowMemoryEngine(window_size=3)
    engine.add_memory("A1", "Year 2020: later")
    ctx = {}
    agent = _agent(memory_config={"display_order": "chronological"})
    MemoryProvider(engine).provide("A1", {"A1": agent}, ctx)
    with pytest.raises(ValueError, match="chronological needs a memory engine"):
        _builder()._format_memory_for_context(ctx, ctx["memory"])
    assert _builder()._format_memory_for_context(ctx, []) == "No memories yet."


def test_format_prompt_prints_engine_order_end_to_end():
    builder = _builder()
    ctx = {"agent_type": "default", "personal": {"id": "A1", "memory": ENGINE_ORDER},
           "memory_display_order": "engine"}
    prompt = builder.format_prompt(ctx)
    assert "- low first\n- padded\n-\n- My reflection" in prompt


def _agent(aid="A1", memory_config=None):
    return SimpleNamespace(id=aid, memory=[], memory_config=memory_config or {})


class _Spy:
    ranking_mode = "legacy"

    def __init__(self, items=None):
        self.calls = []
        self.items = items if items is not None else []

    def retrieve(self, agent, **kw):
        self.calls.append(kw)
        return list(self.items)


@pytest.mark.parametrize("cfg,expected", [
    ({}, "salience"),
    ({"display_order": "salience"}, "salience"),
    ({"display_order": "engine"}, "engine"),
    ({"display_order": "chronological"}, "chronological"),
])
def test_memory_provider_records_display_order_in_context(cfg, expected):
    ctx = {}
    MemoryProvider(_Spy()).provide("A1", {"A1": _agent(memory_config=cfg)}, ctx)
    assert ctx["memory_display_order"] == expected


@pytest.mark.parametrize("bad", ["engine_order", "", "Engine", None, 3])
def test_invalid_display_order_raises_naming_the_key(bad):
    with pytest.raises(ValueError, match="display_order"):
        MemoryProvider(_Spy()).provide(
            "A1", {"A1": _agent(memory_config={"display_order": bad})}, {})


# ---------------------------------------------------------------------------
# MemoryProvider.decision_memory
# ---------------------------------------------------------------------------
def _hc_engine():
    e = HumanCentricMemoryEngine(window_size=5, top_k_significant=2, ranking_mode="legacy", seed=1)
    working = [_item(f"line {i}", 0.3, i, emotion="routine", source="personal", consolidated=True)
               for i in range(12)]
    e.working["A1"] = working
    e.longterm["A1"] = [dict(w, importance=0.3 + 0.01 * i) for i, w in enumerate(working)]
    return e


def test_decision_memory_is_exactly_what_provide_puts_in_the_context():
    cfg = {"composed_retrieval": True, "window_size": 5, "top_k_significant": 2,
           "retrieval_top_k": 7, "display_order": "engine"}
    agent = _agent(memory_config=cfg)
    provider = MemoryProvider(_hc_engine())
    ctx = {}
    provider.provide("A1", {"A1": agent}, ctx)
    assert provider.decision_memory(agent) == ctx["memory"]
    assert len(ctx["memory"]) == 7


def test_decision_memory_passes_the_same_retrieve_arguments_as_provide():
    spy = _Spy()
    cfg = {"composed_retrieval": True, "window_size": 5, "top_k_significant": 2, "retrieval_top_k": 7}
    agent = _agent(memory_config=cfg)
    provider = MemoryProvider(spy)
    provider.provide("A1", {"A1": agent}, {}, env_context={"x": 1}, query="q")
    provider.decision_memory(agent, env_context={"x": 1}, query="q")
    assert spy.calls[0] == spy.calls[1]
    assert spy.calls[0]["window_size"] == 5 and spy.calls[0]["top_k"] == 7


# ---------------------------------------------------------------------------
# LessonProblem.blocking
# ---------------------------------------------------------------------------
class _Model:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts: List[str] = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return json.dumps({"A": self.replies.pop(0)}), object()


def _check(blocking, code="case_check"):
    return lambda text: [LessonProblem(code, "case problem", blocking=blocking)] if "bad" in text else []


def test_lesson_problem_positional_construction_is_not_blocking():
    p = LessonProblem("code", "message")
    assert p.blocking is False


def test_blocking_case_problem_is_retried_once_then_dropped():
    model = _Model(["a bad lesson here", "another bad lesson"])
    result = run_checked_reflection(ReflectionEngine(), prompt="P", agent_id="A", period=1,
                                    llm_call=model, checker=_check(True))
    assert (result.outcome, result.calls) == ("dropped", 2)
    assert [p.code for p in result.first_problems] == ["case_check"]
    assert "case problem" in model.prompts[1]


def test_blocking_case_problem_is_stored_after_a_clean_retry():
    model = _Model(["a bad lesson here", "a good lesson here"])
    result = run_checked_reflection(ReflectionEngine(), prompt="P", agent_id="A", period=1,
                                    llm_call=model, checker=_check(True))
    assert (result.outcome, result.calls, result.lesson) == ("stored_after_retry", 2, "a good lesson here")


def test_non_blocking_problem_stays_a_report_only_flag():
    model = _Model(["a bad lesson here"])
    result = run_checked_reflection(ReflectionEngine(), prompt="P", agent_id="A", period=1,
                                    llm_call=model, checker=_check(False))
    assert (result.outcome, result.calls) == ("stored", 1)
    assert [p.code for p in result.flags] == ["case_check"]


def test_old_foreign_figure_code_still_blocks_without_the_blocking_field():
    model = _Model(["a bad lesson here", "a good lesson here"])
    result = run_checked_reflection(ReflectionEngine(), prompt="P", agent_id="A", period=1,
                                    llm_call=model, checker=_check(False, code="foreign_figure"))
    assert (result.outcome, result.calls) == ("stored_after_retry", 2)
    assert [p.code for p in result.first_problems] == ["foreign_figure"]


# ---------------------------------------------------------------------------
# grounded_reflection_input
# ---------------------------------------------------------------------------
# A tiny case: lines read "Y<year>: text"; a reflection starts "REFL" and its
# fact lines read "F<year>".
def _shown_year(text):
    return int(text[1:text.index(":")]) if text.startswith("Y") else None


def _fact_years(text):
    return [int(w[1:]) for w in text.replace(".", " ").split() if w.startswith("F") and w[1:].isdigit()]


def _is_reflection(item):
    text = item["content"] if isinstance(item, dict) else str(item)
    return text.startswith("REFL")


RECORD = {y: f"Y{y}: full line of {y}" for y in range(1, 9)}


def _call(memory, year_just_ended, record=RECORD):
    return grounded_reflection_input(
        memory, year_just_ended=year_just_ended,
        shown_year=_shown_year, fact_years=_fact_years, is_reflection=_is_reflection,
        shown_line=lambda y: record[y], carried_line=lambda y: f"F{y} fact of {y}")


def test_no_reflection_lists_shown_years_oldest_first_then_the_year_just_ended():
    out = _call(["Y3: a", "Y4: b", "Y2: c"], 5)
    assert [i["year"] for i in out] == [2, 3, 4, 5]
    assert [i["content"] for i in out] == [RECORD[2], RECORD[3], RECORD[4], RECORD[5]]


def test_carried_year_not_shown_uses_the_carried_line():
    memory = ["Y5: a", "Y6: b", {"content": "REFL F2 F3 My thoughts: x"}]
    out = _call(memory, 7)
    assert [(i["year"], i["content"]) for i in out] == [
        (2, "F2 fact of 2"), (3, "F3 fact of 3"), (5, RECORD[5]), (6, RECORD[6]), (7, RECORD[7])]


def test_carried_year_that_is_also_shown_uses_the_shown_line():
    memory = ["Y3: a", "Y4: b", "REFL F3 My thoughts: x"]
    out = _call(memory, 5)
    assert [(i["year"], i["content"]) for i in out][:2] == [(3, RECORD[3]), (4, RECORD[4])]


def test_year_just_ended_already_shown_is_not_duplicated():
    out = _call(["Y4: a", "Y5: b"], 5)
    assert [i["year"] for i in out] == [4, 5]
    assert out[-1]["content"] == RECORD[5]


def test_year_just_ended_named_by_the_reflection_is_not_duplicated_either():
    out = _call(["Y4: a", "REFL F5 My thoughts: x"], 5)
    assert [i["year"] for i in out] == [4, 5]


def test_only_the_last_reflection_is_read_for_carried_years():
    memory = ["REFL F1 My thoughts: x", "Y5: a", "REFL F2 My thoughts: y"]
    assert [i["year"] for i in _call(memory, 6)] == [2, 5, 6]


def test_missing_record_raises_and_is_not_swallowed():
    with pytest.raises(KeyError):
        _call(["Y3: a"], 9)                     # year just ended has no record
    with pytest.raises(KeyError):
        _call(["Y30: a"], 5)                    # shown year has no record
