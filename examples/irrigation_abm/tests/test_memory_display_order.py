"""Irrigation uses the framework's memory and reflection values (2026-11-29).

Before 2026-11-29 ``IrrigationContextBuilder._format_memory`` sorted the memory
lines by band importance and put the reflection last; routine years were
hidden, the significance threshold was 0.6, retries listed the feasible
actions, and the year-end reflection read its own retrieve call. Now the
agent-type YAML sets framework options (``memory.display_order: engine``,
no ``recall_skip_key``, ``consolidation_threshold: 0.0``,
``significant_tie_break: recent``, ``feasible_set_feedback: false``) and the
year-end reflection reads the decision memory through
``MemoryProvider.decision_memory``. Both irrigation configs carry the values.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from broker.components.context.builder import TieredContextBuilder
from broker.components.context.providers import MemoryProvider
from broker.components.cognitive.reflection import ReflectionEngine
from broker.components.memory.engines.humancentric import HumanCentricMemoryEngine
from examples.irrigation_abm import run_experiment
from examples.irrigation_abm.run_experiment import (
    _stored_reflection_fact_years,
)

IRR = Path(run_experiment.__file__).resolve().parent
CONFIGS = [IRR / "config" / "agent_types.yaml",
           IRR / "config_variants" / "simple" / "agent_types.yaml"]


def _load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# both YAMLs carry the framework values
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", CONFIGS, ids=["config", "simple"])
def test_both_irrigation_configs_use_the_framework_values(path):
    cfg = _load(path)
    gm = cfg["global_config"]["memory"]
    assert cfg["irrigation_farmer"]["memory"]["display_order"] == "engine"
    assert cfg["irrigation_farmer"]["keepfix_package"]["MB"] is False
    assert "recall_skip_key" not in gm
    assert gm["consolidation_threshold"] == 0.0
    assert gm["significant_tie_break"] == "recent"
    assert cfg["global_config"]["governance"]["feasible_set_feedback"] is False


@pytest.mark.parametrize("path", CONFIGS, ids=["config", "simple"])
def test_feasible_set_feedback_reads_off_through_the_framework_getter(path):
    from broker.utils.agent_config import AgentTypeConfig
    config = AgentTypeConfig.load(str(path))
    assert config.get_governance_feasible_set_feedback() is False


@pytest.mark.parametrize("path", CONFIGS, ids=["config", "simple"])
def test_keepfix_validation_accepts_mb_off_without_a_skip_key(path):
    package = run_experiment._validate_keepfix_config(_load(path))
    assert package["MB"] is False


# ---------------------------------------------------------------------------
# the prompt prints the engine's order
# ---------------------------------------------------------------------------
def _irrigation_engine():
    """The engine the runner builds from the simple config's memory values."""
    cfg = _load(CONFIGS[1])
    gm = cfg["global_config"]["memory"]
    mem = cfg["irrigation_farmer"]["memory"]
    return HumanCentricMemoryEngine(
        window_size=mem["window_size"], top_k_significant=mem["top_k_significant"],
        consolidation_threshold=gm["consolidation_threshold"],
        decay_rate=gm["decay_rate"], ranking_mode=mem["ranking_mode"], seed=1,
        deterministic_consolidation=gm["deterministic_consolidation"],
        decay_ignore_emotion=gm["decay_ignore_emotion"],
        decay_by_calendar_year=gm["decay_by_calendar_year"],
        reflection_slot=gm["reflection_slot"],
        significant_tie_break=gm["significant_tie_break"],
    ), mem


def _fill(engine, agent):
    """One 2020 shortfall year, then seven fully met years, then a reflection."""
    def add(text, importance, year, kind="outcome"):
        engine.add_memory_for_agent(agent, text, {
            "importance": importance, "emotion": "routine", "source": "personal",
            "type": kind, "year": year})
    add("Year 2020: short year", 0.90, 2020)
    for year in range(2021, 2028):
        add(f"Year {year}: fully met", 0.30, year)
    add("Consolidated Reflection (written in 2027): 2020: you asked for 100 acre-ft, "
        "and you received 50 acre-ft (50.0% unmet). My thoughts: x", 0.60, 2027, "reflection")


def test_prompt_memory_block_is_the_engine_order():
    engine, mem = _irrigation_engine()
    agent = SimpleNamespace(id="A1", memory=[], memory_config=mem)
    _fill(engine, agent)
    builder = TieredContextBuilder(
        agents={"A1": agent}, hub=None, memory_engine=engine,
        prompt_templates={"default": "{memory}", "irrigation_farmer": "{memory}"})
    context = builder.build("A1")
    block = builder._format_memory_for_context(context, context["memory"]).split("\n")
    # the 2 significant lines (highest decayed importance first), the 5 most
    # recent lines oldest to newest, then the reflection last
    assert block[0] == "- Year 2020: short year"
    assert [line[:12] for line in block[2:7]] == [f"- Year {y}:" for y in range(2023, 2028)]
    assert block[-1].startswith("- Consolidated Reflection")
    assert len(block) == 8
    assert context["memory_display_order"] == "engine"


def test_routine_fully_met_years_can_fill_the_significant_slots_at_threshold_zero():
    engine, mem = _irrigation_engine()
    agent = SimpleNamespace(id="A1", memory=[], memory_config=mem)
    _fill(engine, agent)
    texts = [m["content"] for m in MemoryProvider(engine).decision_memory(agent)]
    # 2020 (0.90) and 2022 (0.30, the most recent line outside the window) take
    # the two significant slots. A 0.30 line can do so only at threshold 0.0;
    # at the old 0.6 it never reached long-term memory.
    assert texts[0].startswith("Year 2020:") and texts[1].startswith("Year 2022:")


# ---------------------------------------------------------------------------
# the year-end reflection reads the decision memory and the previous reflection
# ---------------------------------------------------------------------------
def test_stored_reflection_fact_years_ignore_the_header_and_the_lesson():
    text = ("Consolidated Reflection (written in 2027): "
            "2020: you asked for 100 acre-ft and you received 50 acre-ft (50.0% unmet). "
            "2027: you asked for 90 acre-ft, the same as the 90 acre-ft you received the year before, "
            "and you received 90 acre-ft (fully met). My thoughts: in 2019: you asked for more.")
    assert _stored_reflection_fact_years(text) == [2020, 2027]
    assert _stored_reflection_fact_years("Consolidated Reflection (written in 2027): only a lesson") == []


def _outcome(year, request=100, received=100):
    unmet = ""
    if received < request:
        unmet = f" Shortfall: {request - received:,} acre-ft ({100 * (request - received) / request:.1f}% unmet)."
    return (f"Year {year}: Action carried out: maintain demand. You requested {request:,} acre-ft "
            f"and received {received:,} acre-ft.{unmet}")


def _hooks_with_memory(memory_lines, year_record, calendar_year):
    """Hooks over a stub runner whose decision memory is ``memory_lines``."""
    class _Provider(MemoryProvider):
        def __init__(self):
            pass

        def decision_memory(self, agent, **kwargs):
            return list(memory_lines)

    agent = SimpleNamespace(id="A1", is_active=True, drought_count=0,
                            custom_attributes={"narrative_persona": "You are a water user."},
                            memory_config={})
    state = {"water_right": 200_000, "request": 100, "diversion": 100}
    env = SimpleNamespace(current_year=calendar_year, config=SimpleNamespace(ub_supply_mode="subbasin"),
                          prompt_information="simple", get_agent_state=lambda aid: state,
                          get_agent_context=lambda aid: {"basin": "lower_basin"})
    config = SimpleNamespace(get_reflection_config=lambda: {"batch_size": 1},
                             get_reflection_topic=lambda _t: "your water supply and your choices",
                             get_reflection_keep_latest_only=lambda: True)
    prompts = []
    memory = HumanCentricMemoryEngine(window_size=5, top_k_significant=2, seed=1)
    runner = SimpleNamespace(
        agents={"A1": agent}, memory_engine=memory,
        broker=SimpleNamespace(config=config,
                               context_builder=SimpleNamespace(providers=[_Provider()])),
        get_llm_invoke=lambda t: (lambda prompt: prompts.append(prompt) or json.dumps(
            {"answer": "I will keep my request steady."})))
    hooks = run_experiment.IrrigationLifecycleHooks(
        env, runner, [], ReflectionEngine(insight_importance_boost=0.9), None)
    hooks.year_record["A1"] = dict(year_record)
    agent._last_action_context = {"skill_name": "maintain_demand", "year": 6}
    agent._last_year_outcome = dict(state, year=6, calendar_year=calendar_year, preceding_factor=1)
    return hooks, prompts, memory, agent


def test_reflection_input_carries_a_year_named_by_the_previous_reflection():
    """2020 was the shortfall year; the previous reflection named it; the
    decision memory no longer shows it. The reflection input still has it, as
    a fact line, between the shown years and the year just ended."""
    record = {2020: _outcome(2020, 100, 50)}
    record.update({y: _outcome(y) for y in range(2021, 2026)})
    shown = [_outcome(y) for y in range(2023, 2026)]
    previous = ("Consolidated Reflection (written in 2025): "
                "2020: you asked for 100 acre-ft and you received 50 acre-ft (50.0% unmet). "
                "2025: you asked for 100 acre-ft, the same as the 100 acre-ft you received the year before, "
                "and you received 100 acre-ft (fully met). My thoughts: x")
    hooks, prompts, memory, agent = _hooks_with_memory(shown + [previous], record, 2026)
    # the record the reflection reads also needs the year just ended; _outcome_line writes it
    hooks._batch_reflect_grounded(6)
    prompt = prompts[0]
    assert "2020: you asked for 100 acre-ft" in prompt              # carried, as a fact line
    assert record[2023] in prompt and record[2025] in prompt          # shown years, in full
    assert prompt.index("2020: you asked") < prompt.index(record[2023])


def test_reflection_without_a_record_for_a_shown_year_raises():
    shown = [_outcome(2023)]
    hooks, _prompts, _memory, _agent = _hooks_with_memory(shown, {}, 2026)
    with pytest.raises(RuntimeError, match="year record"):
        hooks._batch_reflect_grounded(6)


def test_year_just_ended_line_is_the_one_pre_year_would_write(tmp_path):
    """The record is the single source: a second call for the same year returns
    the recorded text."""
    hooks, _prompts, _memory, agent = _hooks_with_memory([], {}, 2026)
    snapshot = agent._last_year_outcome
    first, _ = hooks._outcome_line(agent, snapshot, "lower_basin")
    second, _ = hooks._outcome_line(agent, snapshot, "lower_basin")
    assert first == second == hooks.year_record["A1"][2026]
