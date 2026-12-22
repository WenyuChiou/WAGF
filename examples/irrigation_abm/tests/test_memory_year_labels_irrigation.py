"""Irrigation wiring of memory.year_labels = relative_with_year.

The decision prompt can show the calendar-year memory lines as "Last year
(2022): ..." instead of "Year 2022: ...". Stored memory keeps "Year 2022:", so
the readers of STORED text (reflection_checks.py, run_experiment's fact-year
reader, the simulation_log memory column) are unchanged; the readers of the
RENDERED prompt (analysis/v3_metrics.py) must give the same result on both forms.
"""
from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from broker.components.context.builder import TieredContextBuilder
from broker.components.memory.engines.humancentric import HumanCentricMemoryEngine
from broker.components.memory.year_labels import relabel_years
from examples.irrigation_abm import run_experiment as rx
from examples.irrigation_abm.analysis import v3_metrics as vm
from examples.irrigation_abm.tests.test_v3_metrics import CFG, _prompt_run

IRR = Path(rx.__file__).resolve().parent
SIMPLE = IRR / "config_variants" / "simple" / "agent_types.yaml"


def _agents(*configs):
    return {f"A{i}": SimpleNamespace(memory_config=c) for i, c in enumerate(configs, 1)}


# ---------------------------------------------------------------------------
# flag wiring
# ---------------------------------------------------------------------------
def test_default_leaves_every_memory_block_alone():
    shared = {"window_size": 5}
    agents = _agents(shared, shared)
    assert rx._apply_memory_year_labels(agents, None) == "absolute"
    assert all(a.memory_config is shared for a in agents.values())


def test_flag_gives_each_farmer_its_own_copy_and_the_year_key():
    shared = {"window_size": 5}
    agents = _agents(shared, shared)
    assert rx._apply_memory_year_labels(agents, "relative_with_year") == "relative_with_year"
    for a in agents.values():
        assert a.memory_config == {"window_size": 5, "year_labels": "relative_with_year",
                                   "year_labels_env_key": "year"}
    assert shared == {"window_size": 5}


def test_yaml_value_flag_override_and_refusals():
    assert rx._apply_memory_year_labels(
        _agents({"year_labels": "relative_with_year"}), None) == "relative_with_year"
    with pytest.raises(ValueError, match="disagree"):
        rx._apply_memory_year_labels(_agents({"year_labels": "relative_with_year"}, {}), None)
    agents = _agents({"year_labels": "relative_with_year"})
    assert rx._apply_memory_year_labels(agents, "absolute") == "absolute"
    assert agents["A1"].memory_config["year_labels"] == "absolute"
    with pytest.raises(ValueError, match="absolute or relative_with_year"):
        rx._apply_memory_year_labels(_agents({"year_labels": "relative"}), None)


def test_cli_flag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_experiment.py"])
    assert rx.parse_args().memory_year_labels is None
    monkeypatch.setattr(sys, "argv", ["run_experiment.py", "--memory-year-labels", "relative_with_year"])
    assert rx.parse_args().memory_year_labels == "relative_with_year"
    monkeypatch.setattr(sys, "argv", ["run_experiment.py", "--memory-year-labels", "relative"])
    with pytest.raises(SystemExit):
        rx.parse_args()


def test_resume_header_key_and_refusal(monkeypatch):
    from broker.utils.run_resume import ResumeError, check_resume_identity
    monkeypatch.setattr(sys, "argv", ["run_experiment.py", "--model", "mock"])
    plain = rx._irrigation_identifying_config(rx.parse_args())
    assert "memory_year_labels" not in plain
    monkeypatch.setattr(sys, "argv", ["run_experiment.py", "--model", "mock",
                                      "--memory-year-labels", "relative_with_year"])
    flagged = rx._irrigation_identifying_config(rx.parse_args())
    assert flagged["memory_year_labels"] == "relative_with_year"
    check_resume_identity(flagged, dict(flagged))
    with pytest.raises(ResumeError):
        check_resume_identity(flagged, plain)
    with pytest.raises(ResumeError):
        check_resume_identity(plain, flagged)


def test_manifest_records_year_labels_only_when_not_absolute(tmp_path):
    engine = HumanCentricMemoryEngine(window_size=5, top_k_significant=2, seed=1)
    for labels, expect in (("absolute", False), ("relative_with_year", True)):
        out = tmp_path / labels
        out.mkdir()
        (out / "reproducibility_manifest.json").write_text("{}", encoding="utf-8")
        rx._record_memory_options_provenance(out, engine, display_order="engine", year_labels=labels)
        manifest = json.loads((out / "reproducibility_manifest.json").read_text(encoding="utf-8"))
        assert ("year_labels" in manifest) is expect
        if expect:
            assert manifest["year_labels"] == "relative_with_year"


def test_default_yaml_does_not_set_year_labels():
    block = yaml.safe_load(SIMPLE.read_text(encoding="utf-8"))["irrigation_farmer"]["memory"]
    assert "year_labels" not in block


# ---------------------------------------------------------------------------
# the prompt the builder renders, relative to the year being decided
# ---------------------------------------------------------------------------
def test_builder_renders_last_year_with_the_calendar_year():
    cfg = yaml.safe_load(SIMPLE.read_text(encoding="utf-8"))
    gm, mem = cfg["global_config"]["memory"], cfg["irrigation_farmer"]["memory"]
    engine = HumanCentricMemoryEngine(
        window_size=mem["window_size"], top_k_significant=mem["top_k_significant"],
        consolidation_threshold=gm["consolidation_threshold"], decay_rate=gm["decay_rate"],
        ranking_mode=mem["ranking_mode"], seed=1,
        deterministic_consolidation=gm["deterministic_consolidation"],
        decay_ignore_emotion=gm["decay_ignore_emotion"],
        decay_by_calendar_year=gm["decay_by_calendar_year"], reflection_slot=gm["reflection_slot"],
        significant_tie_break=gm["significant_tie_break"])
    agent = SimpleNamespace(id="A1", memory=[], memory_config=mem)
    for year in (2026, 2027):
        engine.add_memory_for_agent(agent, f"Year {year}: fully met", {
            "importance": 0.3, "emotion": "routine", "source": "personal", "type": "outcome",
            "year": year})
    engine.add_memory_for_agent(
        agent, "Consolidated Reflection (written in 2027): 2026: you asked for 100 acre-ft, and you "
               "received 100 acre-ft (fully met). My thoughts: keep going.",
        {"importance": 0.6, "emotion": "routine", "source": "personal", "type": "reflection",
         "year": 2027})
    agents = {"A1": agent}
    rx._apply_memory_year_labels(agents, "relative_with_year")
    builder = TieredContextBuilder(
        agents=agents, hub=None, memory_engine=engine,
        prompt_templates={"default": "{memory}", "irrigation_farmer": "{memory}"})
    # The calendar year being decided is the environment's "year"; the loop
    # counter "current_year" (1-based) must not be used.
    context = builder.build("A1", env_context={"year": 2028, "current_year": 10})
    assert context["memory_current_year"] == 2028
    block = builder._format_memory_for_context(context, context["memory"]).split("\n")
    assert block[0] == "- Two years ago (2026): fully met"
    assert block[1] == "- Last year (2027): fully met"
    assert block[2] == ("- Consolidated Reflection (written last year, in 2027): Two years ago (2026): "
                        "you asked for 100 acre-ft, and you received 100 acre-ft (fully met). "
                        "My thoughts: keep going.")
    # the stored memory is untouched
    assert [m["content"][:10] for m in context["memory"]][:2] == ["Year 2026:", "Year 2027:"]


# ---------------------------------------------------------------------------
# readers: stored text (unchanged) vs rendered prompt (same result on both forms)
# ---------------------------------------------------------------------------
FACT = ("2020: you asked for 1,000 acre-ft, the same as the 1,000 acre-ft you received the year before, "
        "and you received 900 acre-ft (10.0% unmet).")
MEMORY_2020 = ("Your memory includes:\n- Year 2019: You chose to maintain demand. You requested 1,000 "
               "acre-ft and received 1,000 acre-ft. Demand fully met.\n")
REFLECTED_2021 = ("Your memory includes:\n- Consolidated Reflection (written in 2020): " + FACT
                  + " My thoughts: I learned to keep my request.\n- Year 2020: You chose to maintain "
                    "demand. You requested 1,000 acre-ft and received 900 acre-ft. Shortfall: 100 "
                    "acre-ft (10.0% unmet).\n")
ABSOLUTE = {("UB2", 2): MEMORY_2020, ("UB2", 3): REFLECTED_2021}
CURRENT = {("UB2", 2): 2020, ("UB2", 3): 2021}


def _relabelled(prompts):
    return {key: relabel_years(text, CURRENT[key], "relative_with_year") for key, text in prompts.items()}


def _with_prompts(run, prompts):
    for key, text in prompts.items():
        run.traces[key] = dataclasses.replace(run.traces[key], prompt=run.traces[key].prompt.replace(
            ABSOLUTE[key], text))
    return run


def test_relabelled_prompts_really_differ():
    rel = _relabelled(ABSOLUTE)
    assert "- Last year (2019): You chose" in rel[("UB2", 2)]
    assert ("(written last year, in 2020): Last year (2020): you asked for" in rel[("UB2", 3)])
    assert rel != ABSOLUTE


def test_memory_block_gives_the_stored_lines_from_either_form():
    for key, text in ABSOLUTE.items():
        assert vm._memory_block(_relabelled({key: text})[key]) == vm._memory_block(text)
    assert vm._memory_block(_relabelled(ABSOLUTE)[("UB2", 3)])[0].startswith(
        "Consolidated Reflection (written in 2020): 2020: you asked for")


def test_reflection_checks_same_on_relabelled_prompts(tmp_path):
    absolute = vm.reflection_checks(_prompt_run(tmp_path / "abs", ABSOLUTE))
    run = _with_prompts(_prompt_run(tmp_path / "rel", ABSOLUTE), _relabelled(ABSOLUTE))
    assert "Last year (2020)" in run.traces[("UB2", 3)].prompt
    relabelled = vm.reflection_checks(run)
    assert relabelled == absolute
    assert (absolute["reflection_lines"], absolute["grounded_reflection_lines"],
            absolute["facts_read"], absolute["fact_mismatches"]) == (1, 1, 1, 0), absolute


def _audit(run):
    out = vm.PromptAudit()
    checker = vm.PromptChecker(run, CFG, CFG.ub_subbasin_supply_variant)
    for key in sorted(run.traces):
        checker.audit(key, run.traces[key].prompt, out)
    return out


def test_prompt_audit_same_on_relabelled_prompts(tmp_path):
    absolute = _audit(_prompt_run(tmp_path / "abs", ABSOLUTE))
    run = _with_prompts(_prompt_run(tmp_path / "rel", ABSOLUTE), _relabelled(ABSOLUTE))
    assert "Last year (2019)" in run.traces[("UB2", 2)].prompt
    relabelled = _audit(run)
    for field in ("mismatches", "unchecked", "numeric_lines", "reflection_lines",
                  "grounded_reflection_lines", "banned_hits"):
        assert getattr(relabelled, field) == getattr(absolute, field), field
    assert absolute.reflection_lines == 1 and absolute.grounded_reflection_lines == 1


def test_a_wrong_memory_year_is_still_caught_on_a_relabelled_prompt(tmp_path):
    wrong = {k: v.replace("Year 2019:", "Year 2015:") for k, v in ABSOLUTE.items()}
    absolute = _audit(_prompt_run(tmp_path / "abs", wrong))
    rel = {k: relabel_years(v, CURRENT[k], "relative_with_year") for k, v in wrong.items()}
    run = _prompt_run(tmp_path / "rel", wrong)
    for key, text in rel.items():
        run.traces[key] = dataclasses.replace(run.traces[key], prompt=run.traces[key].prompt.replace(
            wrong[key], text))
    assert _audit(run).mismatches == absolute.mismatches
    assert any("memory line for 2015" in m for m in absolute.mismatches)


def test_stored_text_readers_keep_the_year_n_form():
    from examples.irrigation_abm.reflection_checks import line_year, parse_outcome_line
    line = ("Year 2022: Action carried out: maintain demand. You requested 1,000 acre-ft and "
            "received 900 acre-ft. Shortfall: 100 acre-ft (10.0% unmet), because x.")
    assert line_year(line) == 2022 and parse_outcome_line(line) is not None
    # the rendered form is not what these readers are given (stored memory is never relabelled)
    assert line_year(relabel_years("- " + line, 2023, "relative_with_year")[2:]) is None
    text = "Consolidated Reflection (written in 2027): " + FACT + " My thoughts: x"
    assert rx._stored_reflection_fact_years(text) == [2020]
