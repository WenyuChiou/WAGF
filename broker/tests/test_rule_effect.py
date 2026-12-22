"""Splitting the effect of rules: a tank worked out by hand, and the reservoir example.

The tank starts at 10 and each step loses what the one agent takes. ``cap`` forbids
taking more than 2; ``low`` forbids taking anything while the tank is below 5. A
blocked choice takes 0.

    without rules: takes 3, 3, 1  -> tank 7, 4, 3
    with rules:    takes 2, 2, 2  -> tank 8, 6, 4
"""
from __future__ import annotations

import csv
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from broker.experiments.rule_effect import NotReproduced, RecordedRun, replay, split_rule_effect
from broker.run import main as run_main
from broker.tools.rule_effect_split import main as split_main
from examples.reservoir_control import ops_case
from examples.reservoir_control.rule_effect_case import ReservoirCase


class Tank:
    rules = ("cap", "low")
    default_choice = 0
    tolerance = {"level": 1e-9}

    def start(self, setup, rules):
        return SimpleNamespace(level=setup["start"], levels=[])

    def begin_step(self, model, step):
        pass

    def breaks(self, model, run, rule, step, agent, choice):
        return choice > 2 if rule == "cap" else choice > 0 and model.level < 5

    def carry_out(self, model, agent, choice):
        model.level -= choice

    def end_step(self, model, step):
        model.levels.append(model.level)

    def outcomes(self, model):
        return {"level": model.levels}

    def summary(self, outcomes):
        return {"final": outcomes["level"][-1]}


def _run(takes, levels, rules=(), start=10):
    return RecordedRun(setup={"start": start}, rules=frozenset(rules),
                       steps=[[("A", take)] for take in takes], outcomes={"level": levels})


WITHOUT = _run([3, 3, 1], [7, 4, 3])
WITH = _run([2, 2, 2], [8, 6, 4], rules=("cap", "low"))


def test_split_matches_the_hand_calculation():
    effect = split_rule_effect(Tank(), WITH, WITHOUT)
    # cap alone: 0, 0, 1 -> 9. low alone: 3, 3, then below 5 so 0 -> 4.
    # both: 0, 0, 1 -> 9; the tank never falls below 5, so `low` blocks nothing.
    assert effect.rows() == [{
        "measure": "final", "without": 3, "with_rules": 4, "difference": 1,
        "rule:cap": 6, "rule:low": 1, "all_rules": 6, "choices": -5}]
    assert effect.blocked == {"cap": 2, "low": 0}
    assert effect.carried_out_against == {"cap": 0, "low": 0}


def test_a_rule_both_runs_enforce_stays_on_and_is_not_split():
    """The second run kept `cap`, so only `low` is split; `cap` still blocks."""
    without = _run([2, 2, 2], [8, 6, 4], rules=("cap",))
    with_rules = _run([2, 2, 1], [8, 6, 5], rules=("cap", "low"))
    (row,) = split_rule_effect(Tank(), with_rules, without).rows()
    assert (row["rule:low"], row["all_rules"], row["choices"]) == (0, 0, 1)
    assert "rule:cap" not in row


def test_a_carried_out_choice_that_breaks_a_rule_is_counted():
    with_rules = _run([3, 2, 2], [7, 5, 3], rules=("cap", "low"))
    assert split_rule_effect(Tank(), with_rules, WITHOUT).carried_out_against == {"cap": 1, "low": 0}


@pytest.mark.parametrize("levels", [[7, 4, 3.1], [7, 4], [7, 4, float("nan")]])
def test_a_log_the_model_does_not_return_is_refused(levels):
    with pytest.raises(NotReproduced, match="run without rules"):
        split_rule_effect(Tank(), WITH, dataclasses.replace(WITHOUT, outcomes={"level": levels}))


@pytest.mark.parametrize("with_rules, without, message", [
    (WITHOUT, WITH, "at least one more"),                                          # swapped
    (dataclasses.replace(WITH, rules=frozenset({"cap", "x"})), WITHOUT, "known to the case"),
    (_run([2, 2, 2], [18, 16, 14], ("cap", "low"), start=20), WITHOUT, "not set up alike"),
    (_run([2, 2], [8, 6], ("cap", "low")), WITHOUT, "same agents in the same steps"),
])
def test_runs_that_are_not_a_pair_are_refused(with_rules, without, message):
    with pytest.raises(ValueError, match=message):
        split_rule_effect(Tank(), with_rules, without)


# --- the reservoir example, through the command line --------------------------

CASE = "examples.reservoir_control.rule_effect_case:ReservoirCase"


@pytest.fixture
def reservoir_pair(tmp_path, monkeypatch):
    """The mock run as shipped, and one whose contract has no dead-pool bound."""
    def run(name):
        out = tmp_path / name
        assert run_main([str(ops_case.CONFIG_PATH), "--model", "mock", "--output", str(out)]) == 0
        return str(out)

    with_rules = run("with")
    contract = ops_case.build_contract()
    monkeypatch.setattr(ops_case, "build_contract", lambda: dataclasses.replace(contract, feasibility=()))
    return with_rules, run("without")


def test_reservoir_example_needs_no_change_to_the_tool(reservoir_pair, capsys):
    capsys.readouterr()
    assert split_main([CASE, "--pair", *reservoir_pair]) == 0
    out, err = capsys.readouterr()
    rows = {row["measure"]: row for row in csv.DictReader(out.splitlines())}
    storage = rows["storage at the end of the last year (maf)"]
    # ops_modules works both numbers out: 2.102 maf at full release, 6.362 at half.
    assert float(storage["without"]) == pytest.approx(2.102, abs=5e-4)
    assert float(storage["with_rules"]) == pytest.approx(6.362, abs=5e-4)
    # The dead-pool rule blocks the choices of year 3 and, with the reservoir by then
    # below dead pool, year 4. But the default action (keep the last release) is the same
    # full release, so all of the gain comes from the operator's new choice.
    assert "'dead_pool_violation': 2" in err
    assert float(storage["rule:dead_pool_violation"]) == float(storage["all_rules"]) == 0
    assert float(storage["choices"]) == float(storage["difference"])


def _reservoir_run(out, monkeypatch, choices):
    """A run without the dead-pool bound that makes these choices (None = keep the release)."""
    asked, contract = iter(choices), ops_case.build_contract()

    def operator(prompt):
        share = next(asked)
        return ops_case.decision_payload("maintain_release" if share is None else "set_release",
                                         magnitude=share or 0.5)
    monkeypatch.setattr(ops_case, "scripted_operator", operator)
    monkeypatch.setattr(ops_case, "build_contract", lambda: dataclasses.replace(contract, feasibility=()))
    assert run_main([str(ops_case.CONFIG_PATH), "--model", "mock", "--years", str(len(choices)),
                     "--output", str(out)]) == 0
    return out


def test_a_recorded_hold_keeps_what_a_rule_changed_before_it(tmp_path, monkeypatch):
    """Year 3 asks for full release and is blocked, so 0.95 of demand stays. The holds
    after it must keep 0.95 and not go back to the full release they had in the run."""
    case = ReservoirCase()
    run = case.load(_reservoir_run(tmp_path / "run", monkeypatch, [1.0, 0.95, 1.0, None, None, None]))
    choices = [choice for ((_, choice),) in run.steps]
    assert choices[:3] == pytest.approx([0.75, 0.7125, 0.75]) and choices[3:] == [None] * 3

    def storage(shares):
        solver, levels = ops_case.make_solver("mock"), []
        for share in shares:  # the share of demand released in each year
            solver.set_value("release_target", 0.75 * share)
            for _ in range(12):
                solver.update()
            levels.append(solver.get_value("storage")[0])
        return levels

    recorded, _ = replay(case, run, (), block=False)
    assert recorded["storage"] == pytest.approx(storage([1, 1, 0.95, 1, 1, 1]), abs=1e-9)
    blocked, broken = replay(case, run, ("dead_pool_violation",), block=True)
    assert broken["dead_pool_violation"] >= 1
    assert blocked["storage"] == pytest.approx(storage([1, 1, 0.95, 0.95, 0.95, 0.95]), abs=1e-9)


@pytest.mark.parametrize("choice, breaks", [(None, False), (0.375, True), (0.6, True), (0.75, False)])
def test_the_flood_rule_judges_a_new_release_and_never_a_hold(choice, breaks):
    case = ReservoirCase()
    model = case.start({"solver": "mock"}, frozenset())
    model.solver.set_value("release_target", 0.375)
    model.series["storage"].append(23.0)  # above 90% of the 24 maf capacity
    assert case.breaks(model, None, "flood_control_overflow", 1, "OPERATOR", choice) is breaks


def test_a_trace_without_the_action_that_ran_is_refused(reservoir_pair, capsys):
    path = Path(reservoir_pair[0]) / "raw" / "operator_traces.jsonl"
    path.write_text(path.read_text(encoding="utf-8").replace('"executed_skill":', '"other":'), encoding="utf-8")
    capsys.readouterr()
    assert split_main([CASE, "--pair", *reservoir_pair]) == 2
    assert "audit.executed_skill_columns" in capsys.readouterr().err


def test_a_rule_that_was_off_or_told_does_not_count_as_enforced(reservoir_pair, capsys):
    """The manifest still lists such a rule; the pair is then no with/without pair."""
    path = Path(reservoir_pair[0]) / "reproducibility_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["thinking_rules_resolved"] == {"operator": ["flood_control_overflow"]}
    manifest["rule_modes_resolved"] = {"flood_control_overflow": "off"}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert ReservoirCase().load(path.parent).rules == {"dead_pool_violation"}
    capsys.readouterr()
    assert split_main([CASE, "--pair", *reservoir_pair]) == 2
    assert "must enforce every rule of the second" in capsys.readouterr().err


def test_command_line_reports_a_bad_pair_and_averages_several(reservoir_pair, capsys):
    capsys.readouterr()
    assert split_main([CASE, "--pair", *reversed(reservoir_pair)]) == 2
    assert "at least one more" in capsys.readouterr().err
    assert split_main(["examples.reservoir_control", "--pair", "a", "b"]) == 2
    assert "package.module:Class" in capsys.readouterr().err
    pair = ["--pair", *reservoir_pair]
    assert split_main([CASE, *pair, *pair]) == 0
    rows = list(csv.DictReader(capsys.readouterr().out.splitlines()))
    assert [row["pair"] for row in rows] == ["with"] * 4 + ["mean of 2"] * 2
    assert rows[4]["difference"] == rows[0]["difference"]


def test_command_line_refuses_pairs_that_split_different_rules(tmp_path, monkeypatch, capsys):
    """Their columns differ, so a mean over them would mix two questions."""
    runs = {"both": WITH, "none": WITHOUT, "cap": _run([2, 2, 1], [8, 6, 5], rules=("cap",))}
    monkeypatch.setattr(Tank, "load", lambda self, path: runs[path.name], raising=False)
    monkeypatch.setattr("broker.tools.rule_effect_split._load_case", lambda spec: Tank())
    assert split_main(["tank", "--pair", "both", "none", "--pair", "cap", "none"]) == 2
    out, err = capsys.readouterr()
    assert "splits other rules than the first" in err and not out
