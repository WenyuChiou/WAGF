"""Crash-resume for a scaffolded domain run through ``python -m broker.run``.

A domain is made with ``broker.tools.scaffold_domain``; its ``run.mock`` slot
is pointed at a test mock that picks each answer from the prompt's hash (so
the answers vary and later prompts depend on earlier answers, through memory)
and can kill the process (``os._exit``, no cleanup runs) after a given number
of calls. Run A runs uninterrupted. Run B is killed in year 3; run B2 resumes
it into a new folder. B2's outputs must equal A's except for run ids and
timestamps. B2 asks the model only for the years B did not finish; its call
log also holds B's lines for the finished years, marked replayed. Every run
is a subprocess, so the kill cannot take pytest down.

Never contacts a model: ``--model mock``.
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from broker.tools.compare_audit_csv import compare as compare_audit_csv
from broker.tools.scaffold_domain import gen_agent_types_yaml, scaffold
from broker.utils.llm_journal import load_journal_for_resume

pytestmark = pytest.mark.slow

REPO_ROOT = Path(__file__).resolve().parents[2]
DOMAIN = "resume_probe"
YEARS = 4
AGENTS = 3
# 3 agents x 2 years = 6 calls finish years 1-2; the 8th call is in year 3.
CRASH_AFTER_CALLS = 8

CRASH_MOCK = r'''
"""Test mock: answers picked from the prompt's sha256; can kill the process."""
import hashlib
import json
import os
import re

from broker.utils.llm_utils import LLMStats

_CRASH_AFTER = int(os.environ.get("WAGF_TEST_CRASH_AFTER_CALLS", "0") or "0")
_LABELS = ["VL", "L", "M", "H", "VH"]
_calls = [0]


def _answer(prompt):
    options = re.findall(r"(\d+)\.\s+\w+", prompt)
    h = int(hashlib.sha256(prompt.encode("utf-8")).hexdigest(), 16)
    payload = {
        "reasoning": "hash-picked test answer",
        "primary_assessment": {"label": _LABELS[h % 5], "reason": "hash-picked test answer"},
        "decision": int(options[(h // 5) % len(options)]) if options else 1,
    }
    text = "<<<DECISION_START>>>\n" + json.dumps(payload) + "\n<<<DECISION_END>>>"
    return text, LLMStats(retries=0, success=True)


def _invoke(prompt, *args, **kwargs):
    reply = _answer(prompt)
    _calls[0] += 1
    if _CRASH_AFTER and _calls[0] >= _CRASH_AFTER:
        os._exit(70)
    return reply


def build_mock(ctx):
    return _invoke
'''


def _make_case(root: Path) -> Path:
    """Scaffold the domain under ``root`` and point its mock slot at the test mock."""
    case = root / DOMAIN
    scaffold(DOMAIN, case, ["act_a", "act_b"], "pmt")
    (case / "crash_mock.py").write_text(CRASH_MOCK.lstrip(), encoding="utf-8")
    config = case / "config" / "agent_types.yaml"
    text = config.read_text(encoding="utf-8")
    assert "mock: mock_llm:build_mock" in text
    config.write_text(text.replace("mock: mock_llm:build_mock", "mock: crash_mock:build_mock"),
                      encoding="utf-8")
    return config


def _run(config: Path, output: Path, *extra: str, crash_after: int = 0):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["WAGF_TEST_CRASH_AFTER_CALLS"] = str(crash_after)
    return subprocess.run(
        [sys.executable, "-m", "broker.run", str(config), "--model", "mock",
         "--years", str(YEARS), "--agents", str(AGENTS), "--output", str(output), *extra],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=300,
    )


def _tail(result) -> str:
    return "\n".join((result.stdout + result.stderr).splitlines()[-30:])


def _jsonl(path: Path, drop=()) -> list:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [{k: v for k, v in row.items() if k not in drop} for row in rows]


def _json(path: Path, drop=()) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if k not in drop}


def _calls_by_step(journal: Path) -> dict:
    """``{step: sorted [(agent_type, prompt hash, content)]}`` of a journal's finished steps."""
    loaded = load_journal_for_resume(journal)
    return {
        step: sorted(
            (rec["agent_type"], rec["prompt_sha256"], rec.get("content"))
            for records in pools.values() for rec in records
        )
        for step, pools in loaded.pools.items()
    }


def test_scaffolded_yaml_turns_the_journal_on():
    raw = yaml.safe_load(gen_agent_types_yaml(DOMAIN, ["act_a", "act_b"], "pmt"))
    assert raw["global_config"]["run"]["llm_journal"] is True


class TestCrashResumeMatchesUninterruptedRun:

    @pytest.fixture(scope="class")
    def runs(self, tmp_path_factory):
        root = tmp_path_factory.mktemp("scaffold_resume")
        config = _make_case(root)
        a, b, b2 = root / "run_a", root / "run_b_crashed", root / "run_b_resumed"
        result = _run(config, a)
        assert result.returncode == 0, _tail(result)
        crashed = _run(config, b, crash_after=CRASH_AFTER_CALLS)
        assert crashed.returncode == 70, "the simulated crash did not happen\n" + _tail(crashed)
        resumed = _run(config, b2, "--resume-from", str(b))
        assert resumed.returncode == 0, _tail(resumed)
        return a, b, b2

    def test_the_crash_left_two_finished_years(self, runs):
        _, b, _ = runs
        assert load_journal_for_resume(b / "llm_journal.jsonl").last_complete_step == 2
        assert not (b / "reproducibility_manifest.json").exists()

    def test_finished_years_came_from_the_journal(self, runs):
        a, _, b2 = runs
        manifest = _json(b2 / "reproducibility_manifest.json")
        assert manifest["replayed_steps"] == 2
        assert manifest["replayed_calls"] == 2 * AGENTS
        assert manifest["source_journal_sha256"]
        assert manifest["replayed_calls_without_call_log"] == 0
        assert _json(b2 / "broker_run.json")["resume_from"] == str(runs[1] / "llm_journal.jsonl")

    def test_resumed_call_log_holds_every_call(self, runs):
        a, b, b2 = runs
        rows_a, rows_b, rows_b2 = (_jsonl(f / "llm_calls.jsonl") for f in (a, b, b2))
        replayed = [r for r in rows_b2 if r.get("replayed")]
        assert len(replayed) == 2 * AGENTS and rows_b2[:2 * AGENTS] == replayed
        # A replayed line is the crashed run's own line, start time and wall time included.
        assert [{k: v for k, v in r.items() if k != "replayed"} for r in replayed] == \
            rows_b[:2 * AGENTS]
        drop = ("started_at_utc", "wall_seconds", "replayed")
        assert [{k: v for k, v in r.items() if k not in drop} for r in rows_b2] == \
            [{k: v for k, v in r.items() if k not in drop} for r in rows_a]
        block_a = _json(a / "run_integrity.json")["llm_call_log"]
        block_b2 = _json(b2 / "run_integrity.json")["llm_call_log"]
        assert "calls_replayed" not in block_a and block_b2["calls_replayed"] == 2 * AGENTS
        drop = ("file_sha256", "calls_replayed")
        assert {k: v for k, v in block_b2.items() if k not in drop} == \
            {k: v for k, v in block_a.items() if k not in drop}
        assert _json(b2 / "reproducibility_manifest.json")["llm_call_log"]["calls_replayed"] == \
            2 * AGENTS

    def test_resumed_journal_holds_every_call_of_the_uninterrupted_run(self, runs):
        a, _, b2 = runs
        assert _calls_by_step(b2 / "llm_journal.jsonl") == _calls_by_step(a / "llm_journal.jsonl")

    def test_decisions_and_audit_match(self, runs):
        a, _, b2 = runs
        assert compare_audit_csv(a / "agent_governance_audit.csv", b2 / "agent_governance_audit.csv",
                                 drop_columns=("timestamp",)) == 0
        with open(a / "agent_governance_audit.csv", encoding="utf-8-sig") as fa, \
                open(b2 / "agent_governance_audit.csv", encoding="utf-8-sig") as fb:
            rows_a = [{k: v for k, v in r.items() if k != "timestamp"} for r in csv.DictReader(fa)]
            rows_b = [{k: v for k, v in r.items() if k != "timestamp"} for r in csv.DictReader(fb)]
        assert rows_a == rows_b and len(rows_a) == YEARS * AGENTS
        assert _jsonl(a / "raw" / "agent_traces.jsonl", drop=("run_id", "timestamp")) == \
            _jsonl(b2 / "raw" / "agent_traces.jsonl", drop=("run_id", "timestamp"))

    def test_memory_and_summaries_match(self, runs):
        a, _, b2 = runs
        assert _jsonl(a / "memory_log.jsonl", drop=("run_id",)) == \
            _jsonl(b2 / "memory_log.jsonl", drop=("run_id",))
        for name in ("governance_summary.json", "validator_health.csv", "config_snapshot.yaml"):
            assert (a / name).read_bytes() == (b2 / name).read_bytes(), name
        assert _json(a / "run_integrity.json", drop=("llm_call_log",)) == \
            _json(b2 / "run_integrity.json", drop=("llm_call_log",))


class TestResumeRefusals:
    """Each refusal stops before build(), so the new output folder is never made."""

    @pytest.fixture(scope="class")
    def crashed(self, tmp_path_factory):
        root = tmp_path_factory.mktemp("scaffold_resume_refusals")
        config = _make_case(root)
        out = root / "run_crashed"
        result = _run(config, out, crash_after=CRASH_AFTER_CALLS)
        assert result.returncode == 70, _tail(result)
        return config, out, root

    def test_same_output_folder_is_refused(self, crashed):
        config, out, _ = crashed
        before = sorted(p.name for p in out.iterdir())
        result = _run(config, out, "--resume-from", str(out))
        assert result.returncode == 2, _tail(result)
        assert "SAME directory" in result.stderr
        assert sorted(p.name for p in out.iterdir()) == before

    def test_changed_seed_is_refused(self, crashed):
        config, out, root = crashed
        new = root / "resumed_seed"
        result = _run(config, new, "--resume-from", str(out), "--seed", "7")
        assert result.returncode == 2, _tail(result)
        assert "identifying setting" in result.stderr and "seed:" in result.stderr
        assert not new.exists()

    def test_edited_config_is_refused(self, crashed):
        config, out, root = crashed
        original = config.read_text(encoding="utf-8")
        try:
            config.write_text(original + "\n# edited after the crash\n", encoding="utf-8")
            new = root / "resumed_edited"
            result = _run(config, new, "--resume-from", str(out))
        finally:
            config.write_text(original, encoding="utf-8")
        assert result.returncode == 2, _tail(result)
        assert "config_sha256" in result.stderr
        assert not new.exists()

    def test_no_journal_flag_conflicts_with_resume(self, crashed):
        config, out, root = crashed
        result = _run(config, root / "resumed_nojournal", "--resume-from", str(out), "--no-llm-journal")
        assert result.returncode == 2, _tail(result)
        assert "--no-llm-journal" in result.stderr

    def test_missing_journal_is_refused(self, crashed):
        config, _, root = crashed
        result = _run(config, root / "resumed_missing", "--resume-from", str(root / "no_such_run"))
        assert result.returncode == 2, _tail(result)
        assert "no journal file found" in result.stderr

    def test_changed_model_digest_is_refused(self, crashed, tmp_path):
        # A re-pulled model under the same tag (audit A3). The mock model has no
        # digest, so the source journal's header is changed in a copy.
        config, out, root = crashed
        lines = (out / "llm_journal.jsonl").read_text(encoding="utf-8").splitlines()
        header = json.loads(lines[0])
        assert header["model_digest"] is None and header["ollama_server_version"] is None
        header["model_digest"] = "sha256:" + "1" * 64
        source = tmp_path / "llm_journal.jsonl"
        source.write_text("\n".join([json.dumps(header), *lines[1:]]) + "\n", encoding="utf-8")
        new = root / "resumed_digest"
        result = _run(config, new, "--resume-from", str(source))
        assert result.returncode == 2, _tail(result)
        assert "model_digest: source='sha256:" in result.stderr
        assert not new.exists()

    def test_changed_agent_model_override_is_refused(self, crashed, tmp_path):
        # Codex review on PR #168: a per-type llm_params.model override is
        # recorded with its digest. The scaffold has no override, so the
        # header records None; a copy that names one stands in for a source
        # run whose override model has since been re-pulled or changed.
        config, out, root = crashed
        lines = (out / "llm_journal.jsonl").read_text(encoding="utf-8").splitlines()
        header = json.loads(lines[0])
        assert "agent_model_identity" in header and header["agent_model_identity"] is None
        header["agent_model_identity"] = {
            "regulator": {"model": "llama3.3:70b", "model_digest": "2" * 64}}
        source = tmp_path / "llm_journal.jsonl"
        source.write_text("\n".join([json.dumps(header), *lines[1:]]) + "\n", encoding="utf-8")
        new = root / "resumed_override"
        result = _run(config, new, "--resume-from", str(source))
        assert result.returncode == 2, _tail(result)
        assert "agent_model_identity: source={'regulator'" in result.stderr
        assert not new.exists()
