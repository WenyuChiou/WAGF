"""Split the effect of a case's rules into what the rules do and what the agents do.

Takes pairs of finished runs, one with the rules and one without, and replays their
recorded choices in the case's own model (no LLM). See
:mod:`broker.experiments.rule_effect` for the four replays::

    python -m broker.tools.rule_effect_split \\
        examples.reservoir_control.rule_effect_case:ReservoirCase \\
        --pair RUN_WITH_RULES RUN_WITHOUT_RULES [--pair ...]

Prints one CSV line per pair and measure, and with several pairs their mean.
Exit code 2 when a pair cannot be compared or does not reproduce its own logs.
"""
from __future__ import annotations

import argparse
import csv
import importlib
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from broker.experiments.rule_effect import split_rule_effect


def _load_case(spec: str) -> Any:
    module, _, name = spec.partition(":")
    if not name:
        raise ValueError(f"case must be written package.module:Class, got {spec!r}")
    return getattr(importlib.import_module(module), name)()


def _means(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_measure: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        by_measure.setdefault(row["measure"], []).append(row)
    return [{key: (f"mean of {len(group)}" if key == "pair" else value if key == "measure"
                   else sum(row[key] for row in group) / len(group))
             for key, value in group[0].items()} for group in by_measure.values()]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("case", help="package.module:Class of the case's replay adapter")
    parser.add_argument("--pair", nargs=2, action="append", required=True, type=Path,
                        metavar=("WITH_RULES", "WITHOUT_RULES"))
    args = parser.parse_args(argv)
    rows: List[Dict[str, Any]] = []
    try:
        case = _load_case(args.case)
        for with_dir, without_dir in args.pair:
            effect = split_rule_effect(case, case.load(with_dir), case.load(without_dir))
            rows += [{"pair": with_dir.name, **row} for row in effect.rows()]
            if list(rows[-1]) != list(rows[0]):
                raise ValueError(f"{with_dir}: this pair splits other rules than the first; run it on its own")
            worst = ", ".join(f"{name} {value:.1e}" for name, value in effect.error.items())
            print(f"{with_dir.name}: both logs reproduced (largest errors: {worst}); "
                  f"choices replaced: {dict(effect.blocked)}", file=sys.stderr)
            if any(effect.carried_out_against.values()):
                print(f"  note: the run with rules carried out choices that break a rule as this "
                      f"case states it: {dict(effect.carried_out_against)}", file=sys.stderr)
    except (OSError, ValueError, KeyError, ImportError, AttributeError) as exc:
        print(f"rule_effect_split: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for row in rows + (_means(rows) if len(args.pair) > 1 else []):
        writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
