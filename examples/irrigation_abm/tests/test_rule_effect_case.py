"""``rule_effect_case.IrrigationCase`` on a scripted 3-year strict / disabled pair."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from broker.experiments.rule_effect import split_rule_effect
from examples.irrigation_abm.analysis.rule_effect_case import IrrigationCase

ROOT = Path(__file__).resolve().parents[3]
HARNESS = Path(__file__).with_name("_hash_scripted_llm_harness.py")


@pytest.mark.skipif(not (ROOT / "ref" / "CRSS_DB" / "CRSS_DB").is_dir(),
                    reason="CRSS reference data not found under ref/")
def test_split_reproduces_both_logs_and_adds_up(tmp_path):
    runs = {}
    for mode in ("strict", "disabled"):
        done = subprocess.run(
            [sys.executable, str(HARNESS), "--model", "mock", "--real", "--years", "3", "--seed", "42",
             "--governance-mode", mode, "--output", str(tmp_path / mode)],
            cwd=ROOT, capture_output=True, text=True, timeout=180)
        assert done.returncode == 0, done.stderr[-2000:]
        runs[mode] = IrrigationCase().load(tmp_path / mode)
    case = IrrigationCase()
    assert runs["strict"].rules == set(case.rules) and not runs["disabled"].rules
    # Raises when the water model does not return what either run logged.
    effect = split_rule_effect(case, runs["strict"], runs["disabled"])
    assert not any(effect.carried_out_against.values())  # the replayed rules are the run's rules
    assert effect.blocked["high_scarcity_no_increase"] and effect.blocked["low_scarcity_no_decrease"]
    rows = {row["measure"]: row for row in effect.rows()}
    request = rows["Upper Basin request over all years (MAF)"]
    assert request["difference"] == pytest.approx(request["all_rules"] + request["choices"])
    assert request["rule:low_scarcity_no_decrease"] > 0 > request["rule:high_scarcity_no_increase"]
    # A rule the run set to off or told is listed in its manifest but was not enforced.
    path = tmp_path / "strict" / "reproducibility_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["rule_modes_resolved"] = {"high_scarcity_no_increase": "told"}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert case.load(path.parent).rules == set(case.rules) - {"high_scarcity_no_increase"}
