"""How often each rule was broken, for one or more finished runs.

Reads the audit CSV and the manifest of each run folder and prints one CSV line
per run, agent type and rule: the rule's mode (``governance.rule_modes``), how many
decisions first proposed an action that breaks it, and how many decisions broke it
in what was carried out. Put runs of several models, or of several modes, on one
command line to compare them::

    python -m broker.tools.rule_mode_report RUN_DIR [RUN_DIR ...]

When retries run out the default action is carried out, and it can break a rule too.
It counts as broken when it is the same action (by name) as the last proposal, which the
rule blocked, or when the coupled model's own check says so
(``projection_default_breach``). Otherwise the audit does not say: those decisions are in
``executed_unknown``, and ``executed_share`` is over the others (empty when there are none).

The runs need ``attempt_columns``, ``initial_proposal_columns`` and
``executed_skill_columns`` under ``global_config.audit`` (they add columns only).
Counts are over decisions the model answered; aborted steps are left out. A rule
has a line when ``rule_modes`` names it or when it blocked a proposal.
Exit code 2 when a file cannot give these counts, or when there is nothing to list.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Set, Tuple

from broker.core.skill_broker_engine import DEFAULT_NOT_CHECKED
from broker.governance.rule_modes import UNENFORCED_MODES

SUFFIX = "_governance_audit.csv"
NEEDED = ("status", "attempt_skills", "attempt_failed_rules", "executed_skill",
          "executed_via_fallback")
#: Present in every row when the run set ``rule_modes``.
UNENFORCED = ("unenforced_rules_broken_first", "unenforced_rules_broken_last")
FIELDS = ("run", "model", "agent_type", "rule", "mode", "decisions",
          "first_proposal_broke", "first_share", "executed_broke", "executed_share",
          "executed_unknown")


def _ids(cell: Optional[str], sep: str) -> Set[str]:
    return {part for part in (cell or "").split(sep) if part}


def _broken(row: Dict[str, str], bounds: FrozenSet[str]) -> Tuple[Set[str], Set[str], bool]:
    """Rules broken by the first proposal and by the action carried out.

    The third value is False when the default action ran and the audit says only which
    of ``bounds`` (the coupled model's own limits) it broke, not which rules.
    """
    per_attempt = [_ids(cell, ",") for cell in row["attempt_failed_rules"].split("|")]
    skills = row["attempt_skills"].split("|")
    parsed = [i for i, skill in enumerate(skills) if skill]
    first = per_attempt[0] | _ids(row.get("unenforced_rules_broken_first"), "|")
    last = (per_attempt[parsed[-1]] | _ids(row.get("unenforced_rules_broken_last"), "|")
            if parsed else set())
    if parsed and row["executed_via_fallback"] != "True":
        return first, last, True
    by_default = _ids(row.get("projection_default_breach"), ";") - {DEFAULT_NOT_CHECKED}
    same_action = bool(parsed) and skills[parsed[-1]] == row["executed_skill"]
    return first, by_default | (last - bounds if same_action else set()), same_action


def report(run_dir: Path) -> Iterator[Dict[str, Any]]:
    manifest = json.loads((run_dir / "reproducibility_manifest.json").read_text(encoding="utf-8"))
    modes = manifest.get("rule_modes_resolved") or {}
    unenforced = sorted(rule for rule, mode in modes.items() if mode in UNENFORCED_MODES)
    feasibility = (manifest.get("coupling_provenance") or {}).get("feasibility") or {}
    declared = frozenset(bound["name"] for bound in feasibility.get("declared") or [])
    paths = sorted(run_dir.glob(f"*{SUFFIX}"))
    if not paths:
        raise ValueError(f"{run_dir} has no *{SUFFIX}")
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            columns = set(reader.fieldnames or [])
            # Without this column nothing says whether the default broke a bound.
            bounds = declared if "projection_default_breach" in columns else frozenset()
            missing = [name for name in NEEDED if name not in columns]
            if missing:
                raise ValueError(
                    f"{path} has no {missing}: run with audit.attempt_columns, "
                    "audit.initial_proposal_columns and audit.executed_skill_columns set to true"
                )
            if unenforced and not columns.issuperset(UNENFORCED):
                raise ValueError(f"{path} does not say how often {unenforced} were broken: "
                                 f"it lacks {sorted(set(UNENFORCED) - columns)}")
            if not modes and columns.intersection(UNENFORCED):
                raise ValueError(f"{run_dir} ran with rule_modes, but its manifest does not say which")
            broken = [_broken(row, bounds) for row in reader if row["status"] != "ABORTED"]
        n = len(broken)
        if not n:
            raise ValueError(f"{path} has no decision the model answered")
        rules = set(modes).union(*(first | executed for first, executed, _ in broken))
        if not rules:
            print(f"rule_mode_report: {path}: no rule blocked any of the {n} decisions, and "
                  "rule_modes names none, so this run has no line", file=sys.stderr)
        for rule in sorted(rules):
            first = sum(rule in f for f, _, _ in broken)
            executed = sum(rule in e for _, e, _ in broken)
            unknown = 0 if rule in bounds else sum(not judged for _, _, judged in broken)
            yield dict(zip(FIELDS, (
                run_dir.name, manifest.get("model", ""), path.name[: -len(SUFFIX)], rule,
                modes.get(rule, "checked"), n,
                first, round(first / n, 4),
                executed, round(executed / (n - unknown), 4) if n > unknown else "", unknown)))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("run_dirs", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        rows = [row for run_dir in args.run_dirs for row in report(run_dir)]
        if not rows:
            raise ValueError("nothing to list")
    except (OSError, ValueError) as exc:
        print(f"rule_mode_report: {exc}", file=sys.stderr)
        return 2
    writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
