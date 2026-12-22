"""ExperimentRunner.install_invoke: a caller-supplied invoke still reaches the model-call log.

Codex P2 on #158: callables written straight into ``runner._llm_cache`` skip the call-log wrap
get_llm_invoke adds, so a scripted-mock run's decision calls were missing from llm_calls.jsonl
and from ``model_roles`` in reproducibility_manifest.json.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from broker.core.experiment_runner import ExperimentRunner
from broker.utils import llm_call_log

ROOT = Path(__file__).resolve().parents[2]


def _bare_runner():
    runner = ExperimentRunner.__new__(ExperimentRunner)
    runner._llm_cache = {}
    runner.config = SimpleNamespace(model="mock")
    return runner


def test_install_invoke_stores_a_wrapped_invoke_that_records_each_call(tmp_path):
    runner = _bare_runner()

    def scripted(prompt):
        return '{"decision": "wait"}'

    installed = runner.install_invoke("operator", scripted, model="mock")
    assert runner._llm_cache["operator"] is installed
    assert installed.__wrapped__ is scripted
    log = llm_call_log.LLMCallLog(tmp_path / "llm_calls.jsonl")
    llm_call_log.activate(log)
    try:
        with llm_call_log.call_context(kind="decision", year=1, agent_ids=["OP"]):
            assert runner.get_llm_invoke("operator")("the prompt") == '{"decision": "wait"}'
    finally:
        llm_call_log.deactivate(log)
        log.close()
    [call] = [json.loads(line) for line in
              (tmp_path / "llm_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert (call["agent_type"], call["kind"], call["options"]["model"], call["prompt"],
            call["reply"]) == ("operator", "decision", "mock", "the prompt",
                               '{"decision": "wait"}')
    assert log.roles_used()["decision"]["agent_type_models"] == [("operator", "mock", 1)]


def test_install_invoke_records_the_installed_model_for_traces_and_the_manifest():
    """Codex P2 on #161: replacing an invoke get_llm_invoke had built left its model and
    decoding options in _llm_resolved_params, so traces named the old model and model_roles
    gave the installed model the old options."""
    runner = _bare_runner()
    runner.config = SimpleNamespace(model="gemma3:4b")
    runner._llm_resolved_params = {
        "operator": {"model": "gemma3:4b", "temperature": 0.7, "num_ctx": 8192}}
    runner.install_invoke("operator", lambda prompt: "", model="mock")
    assert runner._llm_resolved_params["operator"] == {"model": "mock"}
    assert runner._resolve_agent_model_name("operator") == "mock"


def test_install_invoke_on_a_runner_built_without_init_creates_the_record():
    runner = _bare_runner()
    assert not hasattr(runner, "_llm_resolved_params")
    runner.install_invoke("operator", lambda prompt: "", model="mock")
    assert runner._llm_resolved_params == {"operator": {"model": "mock"}}


@pytest.mark.parametrize("model", [None, "", "  ", 3])
def test_install_invoke_needs_the_model_name_it_records(model):
    runner = _bare_runner()
    with pytest.raises(ValueError, match="model must be the non-empty model name"):
        runner.install_invoke("operator", lambda prompt: "", model=model)
    assert runner._llm_cache == {}


def test_install_invoke_refuses_a_non_callable():
    runner = _bare_runner()
    with pytest.raises(TypeError, match="invoke must be callable"):
        runner.install_invoke("operator", "not a function", model="mock")
    assert runner._llm_cache == {}


def _run_reservoir_multidim(out):
    from examples.reservoir_control_multidim.run_reservoir_multidim import main
    assert main(["--model", "mock", "--years", "2", "--output", str(out)]) == 0
    return {"operator"}


def _run_archetype_c(out):
    from examples.coupling_examples.archetype_c_subprocess.run_archetype_c import main
    assert main(["--model", "mock", "--years", "2", "--output", str(out)]) == 0
    return {"sensor_operator"}


def _run_cat_ma(out):
    from examples.cat_model.run_cat_ma import main
    assert main(["--model", "mock", "--years", "2", "--output", str(out)]) == 0
    return {"policyholder", "insurer_ma", "government_ma"}


def _run_quickstart_governance(out):
    # A module-level script: run it the way its usage line does.
    script = ROOT / "examples" / "quickstart" / "02_governance.py"
    done = subprocess.run([sys.executable, str(script), "--output", str(out)], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    return {"simple_agent"}


@pytest.mark.parametrize("run_example", [
    _run_reservoir_multidim, _run_archetype_c, _run_cat_ma, _run_quickstart_governance,
], ids=["reservoir_multidim", "archetype_c", "cat_ma", "quickstart_02_governance"])
def test_example_mock_run_records_its_decision_calls(tmp_path, run_example):
    out = tmp_path / "results"
    agent_types = run_example(out)
    calls = [json.loads(line) for line in
             (out / "llm_calls.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    decisions = [c for c in calls if c["kind"].startswith("decision")]
    assert {c["agent_type"] for c in decisions} == agent_types
    assert all(c["options"]["model"] == "mock" and c["reply"] for c in decisions)
    manifest = json.loads((out / "reproducibility_manifest.json").read_text(encoding="utf-8"))
    decision = manifest["model_roles"]["decision"]
    assert decision["calls"] == len(decisions)
    assert {(e["agent_type"], e["model"], e["endpoint"]) for e in decision["entries"]} == {
        (agent_type, "mock", "mock") for agent_type in agent_types}
    resolved = manifest["llm_params_resolved"]
    assert {t: resolved.get(t) for t in agent_types} == {t: {"model": "mock"} for t in agent_types}
