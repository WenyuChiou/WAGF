"""governance.rule_modes: each YAML rule is off, told, checked, or told and checked.

The run-level cases use a scripted operator that always wants to pump. The well is
at its use limit, so ``use_limit`` (an identity rule) forbids pumping; ``calm``
(a thinking rule) forbids draining when need is high.
"""
from __future__ import annotations

import copy
import csv
import json
import sys
from textwrap import dedent
from uuid import uuid4

import pytest
import yaml

from broker.components.context.tiered import BaseAgentContextBuilder, TieredContextBuilder
from broker.governance.rule_modes import (
    ToldRuleError, enforced_rule_ids, parse_rule_modes, told_rules_text)
from broker.run import main
from broker.tools.rule_mode_report import main as rule_mode_report
from broker.tools.validate_prompt import main as validate_prompt
from broker.utils.agent_config import AgentTypeConfig
from examples.reservoir_control import ops_case

TELL = "You may not pump more than {limit_af} acre-feet a year."
TOLD = "You may not pump more than 100 acre-feet a year."

CASE = '''
    import json
    from broker.agents import AgentConfig, BaseAgent
    from broker.agents.base import Skill
    from broker.interfaces.skill_types import ExecutionResult
    from broker.utils.llm_utils import LLMStats
    from broker.utils.retry_prompt import PLAIN_RETRY_HEADER

    class World:
        def advance_step(self):
            return {"current_year": 1}

        def execute_skill(self, approved_skill):
            return ExecutionResult(success=True, state_changes={})

    def build(ctx):
        return World()

    def agents(ctx):
        agent = BaseAgent(AgentConfig(
            name="A", agent_type="farmer", state_params=[], objectives=[], constraints=[],
            skills=[Skill(s, s, None, "none") for s in ("wait", "pump", "drain")]))
        agent.dynamic_state.update({"at_limit": True, "limit_af": 100})
        return {"A": agent}

    def scripted(prompt):
        menu = prompt.split("MENU", 1)[1]
        retry = prompt.startswith(PLAIN_RETRY_HEADER)
        want = WANT if WANT + "_words" in menu and not retry else "wait"
        number = next(line.split(".")[0] for line in menu.splitlines() if want + "_words" in line)
        body = json.dumps({"NEED_LABEL": "H", "decision": int(number)})
        return f"<<<DECISION_START>>>\\n{body}\\n<<<DECISION_END>>>", LLMStats()

    WANT = "pump"

    def mock(ctx):
        return {"farmer": scripted}
'''


def _config() -> dict:
    return {
        "global_config": {
            "run": {"world": "wells:build", "agents": "wells:agents", "mock": "wells:mock"},
            "governance": {"max_retries": 1},
            "audit": {"attempt_columns": True, "initial_proposal_columns": True,
                      "executed_skill_columns": True},
        },
        "farmer": {
            "psychological_framework": "generic",
            "prompt_template": "FACTS\n{told_rules}\nMENU\n{options_text}\n\n{response_format}",
            "actions": [{"id": "wait", "aliases": ["1"]}, {"id": "pump", "aliases": ["2"]},
                        {"id": "drain", "aliases": ["3"]}],
            "parsing": {
                "full_disclosure": True,  # show every option the rules leave
                "skill_map": {"1": "wait", "2": "pump", "3": "drain"},
                "constructs": {"NEED_LABEL": {"keywords": ["need"], "regex": "(VL|L|M|H|VH)"}},
            },
            "response_format": {
                "delimiter_start": "<<<DECISION_START>>>", "delimiter_end": "<<<DECISION_END>>>",
                "fields": [{"key": "NEED_LABEL", "type": "text", "required": False},
                           {"key": "decision", "type": "choice", "required": True}],
            },
            "governance": {
                "strict": {
                    "identity_rules": [{
                        "id": "use_limit", "precondition": "at_limit", "blocked_skills": ["pump"],
                        "level": "ERROR", "message": "The well is at its limit.", "tell": TELL}],
                    "thinking_rules": [{
                        "id": "calm", "conditions": [{"construct": "NEED_LABEL", "values": ["H"]}],
                        "blocked_skills": ["drain"], "level": "ERROR",
                        "message": "Do not drain when need is high."}],
                },
                "disabled": {"identity_rules": [], "thinking_rules": []},
            },
        },
    }


def _registry(pump_precondition=()) -> dict:
    return {"default_skill": "wait", "skills": [
        {"skill_id": s, "description": f"{s}_words", "eligible_agent_types": ["farmer"],
         "preconditions": list(pump_precondition) if s == "pump" else []}
        for s in ("wait", "pump", "drain")]}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """``run(modes, ...)`` → (audit row, first prompt, executed skill, manifest).

    With ``refused=<text>`` the run must stop before the first decision and say so.
    """
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("GOVERNANCE_PROFILE", "strict")
    folders = []

    def _run(modes=None, want="pump", profile="strict", edit=None, registry=None, refused=None):
        folder = tmp_path / f"case_{uuid4().hex}"
        folders.append(folder.name)
        path = folder / "config" / "agent_types.yaml"
        path.parent.mkdir(parents=True)
        (folder / "__init__.py").touch()
        (folder / "wells.py").write_text(
            dedent(CASE).replace('WANT = "pump"', f'WANT = "{want}"'), encoding="utf-8")
        data = _config()
        if modes is not None:
            data["global_config"]["governance"]["rule_modes"] = modes
        if edit:
            edit(data)
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        path.with_name("skill_registry.yaml").write_text(
            yaml.safe_dump(registry or _registry()), encoding="utf-8")
        monkeypatch.setenv("GOVERNANCE_PROFILE", profile)
        out = folder / "out"
        code = main([str(path), "--model", "mock", "--years", "1", "--output", str(out),
                     "--governance", profile])
        if refused:
            assert code == 2 and refused in capsys.readouterr().err
            return None
        assert code == 0
        _run.out = out  # the run folder, for the report tool
        with (out / "farmer_governance_audit.csv").open(encoding="utf-8-sig", newline="") as fh:
            row = list(csv.DictReader(fh))[0]
        lines = (out / "raw" / "farmer_traces.jsonl").read_text(encoding="utf-8").splitlines()
        trace = next(r for r in map(json.loads, lines) if "step_id" in r)
        manifest = json.loads((out / "reproducibility_manifest.json").read_text(encoding="utf-8"))
        return row, trace["input"], row.get("executed_skill"), manifest

    yield _run
    for name in list(sys.modules):
        if name.split(".")[0] in folders:
            sys.modules.pop(name, None)


# --- the four modes, end to end ---------------------------------------------

def test_checked_is_the_default_and_adds_nothing(run):
    plain = run()
    row, prompt, executed, manifest = plain
    assert executed == "wait"
    assert "pump_words" not in prompt.split("MENU")[1]  # the menu leaves it out
    assert TOLD not in prompt
    assert "unenforced_rules_broken_first" not in row
    assert manifest["rule_modes_resolved"] == {}
    # Naming the default explicitly changes neither the prompt nor the outcome.
    row2, prompt2, executed2, manifest2 = run({"use_limit": "checked"})
    assert (prompt2, executed2) == (prompt, executed)
    assert manifest2["rule_modes_resolved"] == {"use_limit": "checked"}


@pytest.mark.parametrize("mode", ["told", "off"])
def test_an_identity_rule_that_is_not_enforced(run, mode):
    row, prompt, executed, manifest = run({"use_limit": mode})
    assert executed == "pump"  # still on the menu, not blocked
    assert (TOLD in prompt) is (mode == "told")
    assert row["failed_rules"] == ""
    assert row["warning_rules"] == "use_limit"
    assert row["unenforced_rules_broken_first"] == "use_limit"
    assert row["unenforced_rules_broken_last"] == "use_limit"
    assert manifest["rule_modes_resolved"] == {"use_limit": mode}


def test_told_and_checked(run):
    row, prompt, executed, _ = run({"use_limit": "told_and_checked"})
    assert TOLD in prompt
    assert executed == "wait"
    assert row["unenforced_rules_broken_first"] == ""


@pytest.mark.parametrize("mode", ["checked", "told_and_checked"])
def test_a_checked_rule_can_leave_its_option_on_the_menu(run, mode):
    def edit(data):
        data["farmer"]["governance"]["strict"]["identity_rules"][0]["menu_filter"] = False

    row, prompt, executed, _ = run({"use_limit": mode}, edit=edit)
    assert "2. pump_words" in prompt
    assert (TOLD in prompt) is (mode == "told_and_checked")
    assert (row["initial_skill"], row["failed_rules"]) == ("pump", "use_limit")
    assert (row["retry_count"], executed) == ("1", "wait")


def test_fixed_option_numbers_with_an_option_off_the_menu(run):
    def edit(data):
        data["global_config"]["governance"]["stable_option_ids"] = True

    _, prompt, executed, _ = run({"calm": "off"}, want="drain", edit=edit)
    menu = prompt.split("MENU")[1]
    assert "1. wait_words\n3. drain_words" in menu and "pump_words" not in menu
    assert executed == "drain"


def test_a_thinking_rule_can_be_turned_off(run):
    assert run(want="drain")[2] == "wait"
    row, _, executed, _ = run({"calm": "off"}, want="drain")
    assert executed == "drain"
    assert row["unenforced_rules_broken_last"] == "calm"


def test_the_manifest_tells_which_rules_were_enforced(run):
    """A rule set to off or told is still in the manifest's list of rules."""
    assert enforced_rule_ids(run()[3], "farmer") == {"use_limit", "calm"}
    for modes, enforced in (({"calm": "off"}, {"use_limit"}), ({"use_limit": "told"}, {"calm"}),
                            ({"use_limit": "told_and_checked"}, {"use_limit", "calm"})):
        manifest = run(modes)[3]
        assert manifest["thinking_rules_resolved"] == {"farmer": ["calm"]}
        assert enforced_rule_ids(manifest, "farmer") == enforced


def test_yaml_off_without_quotes_is_the_mode_off():
    assert yaml.safe_load("a: off") == {"a": False}  # why parse_rule_modes accepts it
    assert parse_rule_modes({"a": False}) == {"a": "off"}


# --- a setting that would not do what it says is refused ----------------------

@pytest.mark.parametrize("modes, message", [
    ({"use_limit": "tell"}, "has mode 'tell'"),
    ({"use_limit": True}, "has mode True"),
    ({"use_limt": "told"}, "use_limt"),
    ({"calm": "told"}, "no `tell:` sentence"),
    (["use_limit"], "must map rule ids"),
])
def test_bad_modes_fail_at_load(tmp_path, modes, message):
    data = _config()
    data["global_config"]["governance"]["rule_modes"] = modes
    path = tmp_path / "agent_types.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        AgentTypeConfig.load(str(path), force_reload=True)


@pytest.mark.parametrize("tell", ["at most {limit_af", "at most {a.b}", "at most {}"])
def test_bad_tell_fails_at_load(tmp_path, tell):
    data = _config()
    data["global_config"]["governance"]["rule_modes"] = {"use_limit": "told"}
    data["farmer"]["governance"]["strict"]["identity_rules"][0]["tell"] = tell
    path = tmp_path / "agent_types.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match="use_limit"):
        AgentTypeConfig.load(str(path), force_reload=True)


def test_registry_precondition_that_would_still_block_is_refused(run):
    registry = _registry(pump_precondition=["not at_limit"])
    run({"use_limit": "told"}, registry=registry, refused="skill registry")
    assert run({"use_limit": "told_and_checked"}, registry=registry)[2] == "wait"


def test_profile_without_the_rule_is_refused(run):
    run({"use_limit": "told"}, profile="disabled", refused="'disabled' does not have these rules")


@pytest.mark.parametrize("mode", ["checked", "told_and_checked"])
def test_a_checked_mode_for_a_rule_that_never_blocks_is_refused(run, mode):
    def edit(data):
        data["farmer"]["governance"]["strict"]["identity_rules"][0]["level"] = "WARNING"
    run({"use_limit": mode}, edit=edit, refused="level is not ERROR")
    assert run({"use_limit": "told"}, edit=edit)[2] == "pump"


def test_feedback_advice_is_refused_with_an_unenforced_rule(run):
    def edit(data):
        data["global_config"]["governance"]["advise_mode"] = "feedback"
        data["global_config"]["audit"] = {}
    run({"use_limit": "off"}, edit=edit, refused="advise_mode 'feedback'")


def _advise(data, mode="advise"):
    data["global_config"]["governance"]["advise"] = {"mode": mode, "rule_ids": ["use_limit"]}
    data["global_config"]["audit"] = {}


@pytest.mark.parametrize("mode", ["off", "told", "checked", "told_and_checked"])
def test_a_mode_for_a_rule_that_only_advises_is_refused(run, mode):
    run({"use_limit": mode}, edit=_advise, refused="governance.advise.rule_ids both name")


def test_advice_on_another_rule_or_switched_off_is_not_refused(run):
    manifest = run({"calm": "checked"}, edit=_advise)[3]
    assert enforced_rule_ids(manifest, "farmer") == {"calm"}  # use_limit only advised
    manifest = run({"use_limit": "checked"}, edit=lambda data: _advise(data, "off"))[3]
    assert enforced_rule_ids(manifest, "farmer") == {"use_limit", "calm"}


def _without_placeholder(data):
    data["farmer"]["prompt_template"] = data["farmer"]["prompt_template"].replace("{told_rules}\n", "")


def test_template_without_the_placeholder_is_refused(run, tmp_path, capsys):
    with pytest.raises(ToldRuleError, match="does not state them"):
        run({"use_limit": "told"}, edit=_without_placeholder)
    # and before any run, by the config check
    path = tmp_path / "agent_types.yaml"
    for edit, expected in ((_without_placeholder, True), (lambda data: None, False)):
        data = _config()
        data["global_config"]["governance"]["rule_modes"] = {"use_limit": "told"}
        edit(data)
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        validate_prompt([str(path)])
        text = capsys.readouterr().out
        assert ("the prompt template has no {told_rules}" in text) is expected
        assert "not in broker-filled" not in text


def test_a_told_value_the_prompt_does_not_have_raises():
    assert told_rules_text([("r", TELL)], {"limit_af": 100}) == TOLD
    for values in ({}, {"limit_af": None}):
        with pytest.raises(ToldRuleError, match="limit_af"):
            told_rules_text([("r", TELL)], values)


# --- the count of broken rules, comparable across modes -----------------------

@pytest.mark.parametrize("mode, policy, first, executed", [
    ("checked", "default", 1, 0),       # sent back, then the agent waits
    ("checked", "keep_proposal", 1, 0),
    ("off", "default", 1, 1),           # carried out as proposed
])
def test_report_counts_a_broken_rule_in_each_mode(run, capsys, mode, policy, first, executed):
    def edit(data):
        data["global_config"]["governance"]["on_retry_exhausted"] = policy
    run({"calm": mode}, want="drain", edit=edit)
    capsys.readouterr()
    assert rule_mode_report([str(run.out)]) == 0
    (line,) = csv.DictReader(capsys.readouterr().out.splitlines())
    assert (line["rule"], line["mode"], line["model"], line["decisions"]) == ("calm", mode, "mock", "1")
    assert (line["first_proposal_broke"], line["executed_broke"]) == (str(first), str(executed))


def test_report_reads_an_exhausted_retry(run, capsys):
    """The proposal itself ran, or another action ran that the audit did not judge."""
    for policy, executed in (("default", ("0", "", "1")), ("keep_proposal", ("1", "1.0", "0"))):
        def edit(data):
            data["global_config"]["governance"].update(on_retry_exhausted=policy, max_retries=0)
        run({"calm": "checked"}, want="drain", edit=edit)
        capsys.readouterr()
        assert rule_mode_report([str(run.out)]) == 0
        (line,) = csv.DictReader(capsys.readouterr().out.splitlines())
        assert line["first_proposal_broke"] == "1"
        assert (line["executed_broke"], line["executed_share"], line["executed_unknown"]) == executed


def test_report_counts_a_default_action_that_breaks_the_rule(run, capsys):
    """The rule forbids waiting, and waiting is also what runs when retries run out."""
    def edit(data):
        data["global_config"]["governance"]["max_retries"] = 1
        rules = data["farmer"]["governance"]["strict"]["thinking_rules"]
        rules[0]["blocked_skills"] = ["wait"]
    row, *_ = run({"calm": "checked"}, want="wait", edit=edit)
    assert (row["executed_skill"], row["executed_via_fallback"]) == ("wait", "True")
    capsys.readouterr()
    assert rule_mode_report([str(run.out)]) == 0
    (line,) = csv.DictReader(capsys.readouterr().out.splitlines())
    assert (line["executed_broke"], line["executed_share"], line["executed_unknown"]) == ("1", "1.0", "0")


def test_report_reads_the_models_own_check_of_the_default(tmp_path, monkeypatch, capsys):
    """Reservoir: from year 3 on the operator insists on full release. That is blocked,
    and keeping the last release (0.9 of demand) runs the reservoir below dead pool too."""
    asked = iter([1.0, 0.9])
    monkeypatch.setattr(ops_case, "scripted_operator", lambda prompt: ops_case.decision_payload(
        "set_release", magnitude=next(asked, 1.0)))
    out = tmp_path / "out"
    assert main([str(ops_case.CONFIG_PATH), "--model", "mock", "--years", "3", "--output", str(out)]) == 0
    with (out / "operator_governance_audit.csv").open(encoding="utf-8-sig", newline="") as handle:
        row = list(csv.DictReader(handle))[2]
    assert (row["attempt_skills"].split("|")[-1], row["executed_skill"]) == ("set_release", "maintain_release")
    assert row["projection_default_breach"] == "dead_pool_violation"
    capsys.readouterr()
    assert rule_mode_report([str(out)]) == 0
    (line,) = csv.DictReader(capsys.readouterr().out.splitlines())
    assert (line["rule"], line["decisions"], line["first_proposal_broke"]) == ("dead_pool_violation", "3", "1")
    assert (line["executed_broke"], line["executed_unknown"]) == ("1", "0")
    _drop_columns(out, "projection_default_breach", agent_type="operator")
    assert rule_mode_report([str(out)]) == 0
    (line,) = csv.DictReader(capsys.readouterr().out.splitlines())
    assert (line["executed_broke"], line["executed_unknown"]) == ("0", "1")


def test_report_needs_the_attempt_columns(run, capsys):
    run({"calm": "off"}, edit=lambda data: data["global_config"].update(audit={}))
    assert rule_mode_report([str(run.out)]) == 2
    err = capsys.readouterr().err
    for setting in ("attempt_columns", "initial_proposal_columns", "executed_skill_columns"):
        assert f"audit.{setting}" in err


def _drop_columns(out, *names, agent_type="farmer"):
    path = out / f"{agent_type}_governance_audit.csv"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = [{k: v for k, v in row.items() if k not in names} for row in csv.DictReader(handle)]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize("column", ["unenforced_rules_broken_first", "unenforced_rules_broken_last", "status"])
def test_report_refuses_a_file_without_a_count_it_needs(run, capsys, column):
    """Without the column an `off` rule would read as never broken."""
    run({"calm": "off"}, want="drain")
    _drop_columns(run.out, column)
    assert rule_mode_report([str(run.out)]) == 2
    out, err = capsys.readouterr()
    assert column in err and "calm,off" not in out


def test_report_refuses_modes_the_manifest_does_not_name(run, capsys):
    """Without them an `off` rule would be printed as `checked`."""
    run({"calm": "off"}, want="drain")
    path = run.out / "reproducibility_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    del manifest["rule_modes_resolved"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert rule_mode_report([str(run.out)]) == 2
    assert "manifest does not say which" in capsys.readouterr().err


def test_report_never_leaves_a_run_out_silently(run, capsys):
    run(want="wait")
    quiet = str(run.out)
    capsys.readouterr()
    assert rule_mode_report([quiet]) == 2
    out, err = capsys.readouterr()
    assert not out and "no rule blocked any of the 1 decisions" in err
    run({"calm": "checked"}, want="wait")  # named, so its zero is printed
    capsys.readouterr()
    assert rule_mode_report([quiet, str(run.out)]) == 0
    out, err = capsys.readouterr()
    (line,) = csv.DictReader(out.splitlines())
    assert (line["rule"], line["first_proposal_broke"], line["executed_broke"]) == ("calm", "0", "0")
    assert "this run has no line" in err


# --- both prompt builders ----------------------------------------------------

def _context(builder):
    if builder is BaseAgentContextBuilder:
        return {"agent_id": "A", "agent_type": "farmer", "state": {"limit_af": 100}}
    return {"agent_id": "A", "agent_type": "farmer", "personal": {"id": "A", "limit_af": 100}}


@pytest.mark.parametrize("builder", [BaseAgentContextBuilder, TieredContextBuilder])
def test_both_builders_fill_the_placeholder(tmp_path, monkeypatch, builder):
    monkeypatch.setenv("GOVERNANCE_PROFILE", "strict")
    for modes, expected in (({"use_limit": "told"}, f"[{TOLD}]"), ({}, "[]")):
        data = copy.deepcopy(_config())
        data["global_config"]["governance"]["rule_modes"] = modes
        path = tmp_path / f"{len(modes)}.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        made = builder(agents={}, yaml_path=str(path), prompt_templates={"farmer": "[{told_rules}]"},
                       **({"hub": None} if builder is TieredContextBuilder else {}))
        assert expected in made.format_prompt(_context(builder))
