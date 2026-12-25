"""Does the group of agents look like people? A report on finished runs; it blocks nothing.

Rules check one decision at a time. Every decision can be sensible while the group is
unlike people: all agents do the same thing, or nearly all of them end up taking an action
that few people take. This tool reads the tables of each run folder and prints CSV lines of
one shape, a ``value`` against a range from ``low`` to ``high``:

* how varied the agents are, against the same actions dealt out again at random among the
  agents of each step (no language model);
* with ``--group COLUMN``, which group took which action, against group labels dealt out
  again among the agents;
* with ``--patterns FILE``, the patterns you wrote down, against the range you gave each.

::

    python -m broker.tools.population_report RUN_DIR [RUN_DIR ...] --patterns patterns.yaml

The first ``--table`` gives the rows, one per agent and step; later tables add columns.
``docs/guides/population_report_guide.md`` explains the lines and the pattern file.
Exit code 0 whatever the report says, 2 when a file cannot give these numbers.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import math
import random
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path
from statistics import pstdev
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import yaml

FIELDS = ("run", "measure", "item", "value", "low", "high", "position", "basis")
DRAWS = 200
#: Keys each measure needs in the pattern file, next to name, source, measure and range.
MEASURES = {
    "ever_share": {"column", "value"},
    "median_spell": {"column", "value"},
    "change_after": {"column", "event"},
    "correlation": {"column", "with"},
}
COMMON = {"name", "source", "measure", "range"}

#: One agent's rows by step. A step the agent has no row for is absent.
History = Dict[float, Dict[str, str]]


def note(text: str) -> None:
    print(f"population_report: {text}", file=sys.stderr)


def number(cell: Optional[str], column: str) -> float:
    try:
        value = float(cell or "")
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"column {column} has {cell!r} where a number is needed")
    return value


# --- reading -----------------------------------------------------------------

def read_run(run_dir: Path, tables: Optional[Sequence[str]], agent: str, step: str,
             columns: Sequence[str]) -> Dict[str, History]:
    """``{agent: {step: {column: cell}}}`` with the columns asked for."""
    paths = [run_dir / name for name in tables or ()]
    if not paths:
        paths = sorted(run_dir.glob("*_governance_audit.csv"))
        if len(paths) != 1:
            raise ValueError(f"{run_dir} has {len(paths)} *_governance_audit.csv: name one with --table")
    agents: Dict[str, History] = {}
    missing = set(columns)
    for place_in_list, path in enumerate(paths):
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            names = set(reader.fieldnames or [])
            if not {agent, step} <= names:
                raise ValueError(f"{path} has no column {sorted({agent, step} - names)}")
            take = sorted(missing & names)
            missing -= names
            seen, matched, filled = set(), False, set()
            for row in reader:
                if not row[agent]:
                    raise ValueError(f"{path}, line {reader.line_num}: no {agent}")
                key = (row[agent], number(row[step], step))
                if key in seen:
                    raise ValueError(f"{path} has two rows for agent {key[0]} at {step} {row[step]}")
                seen.add(key)
                if place_in_list == 0:
                    agents.setdefault(key[0], {})[key[1]] = {}
                cells = agents.get(key[0], {}).get(key[1])
                if cells is not None:
                    matched = True
                    cells.update({name: row[name] or "" for name in take})
                    filled.update(name for name in take if row[name])
            if seen and not matched:
                raise ValueError(f"{path} shares no {agent} and {step} with {paths[0]}")
            if set(take) - filled:
                raise ValueError(f"{path}: nothing in the column {sorted(set(take) - filled)}")
    if missing:
        raise ValueError(f"{run_dir}: no table has the column {sorted(missing)}")
    if not agents:
        raise ValueError(f"{paths[0]} has no rows")
    gaps = 0
    for history in agents.values():
        for cells in history.values():
            gaps += len(cells) < len(columns)
            for name in columns:
                cells.setdefault(name, "")
    if gaps:
        note(f"{run_dir}: {gaps} rows have no match in a later table; those cells count as empty")
    return agents


def read_patterns(path: Path) -> List[Dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    patterns = data.get("patterns") if isinstance(data, dict) else None
    if not isinstance(patterns, list) or not patterns:
        raise ValueError(f"{path} needs a list under 'patterns'")
    for count, pattern in enumerate(patterns, 1):
        where = f"{path}, pattern {count}"
        if not isinstance(pattern, dict) or str(pattern.get("measure")) not in MEASURES:
            raise ValueError(f"{where}: measure must be one of {sorted(MEASURES)}")
        needed = COMMON | MEASURES[pattern["measure"]]
        optional = {"order"} if pattern["measure"] in ("change_after", "correlation") else set()
        if not needed <= set(pattern) <= needed | optional:
            raise ValueError(f"{where}: {pattern['measure']} takes the keys {sorted(needed)}"
                             + (f" and may have {sorted(optional)}" if optional else ""))
        limits = pattern["range"]
        if not (isinstance(limits, list) and len(limits) == 2
                and all(type(limit) in (int, float) for limit in limits) and limits[0] <= limits[1]):
            raise ValueError(f"{where}: range must be [low, high]")
        for name in ("event", "with"):
            if name in pattern and (not isinstance(pattern[name], dict)
                                    or set(pattern[name]) != {"column", "value"}):
                raise ValueError(f"{where}: {name} takes a column and a value")
        if not all(isinstance(column, str) for column in pattern_columns(pattern)):
            raise ValueError(f"{where}: a column must be a name")
        order = pattern.get("order", ["-"])
        if not isinstance(order, list) or not order or len(set(map(str, order))) < len(order):
            raise ValueError(f"{where}: order must be a list of different labels")
        if not str(pattern["source"] or "").strip():
            raise ValueError(f"{where}: say where the range comes from in 'source'")
    return patterns


def pattern_columns(pattern: Dict[str, Any]) -> List[str]:
    other = pattern.get("event") or pattern.get("with")
    return [pattern["column"]] + ([other["column"]] if other else [])


# --- the measures of the pattern file ----------------------------------------

def _is(spec: Dict[str, Any], agents: Dict[str, History]) -> Callable[[Dict[str, str]], bool]:
    """Test of one row for ``{column, value}``; ``value`` may be a list."""
    wanted = spec["value"] if isinstance(spec["value"], list) else [spec["value"]]
    values = {str(value) for value in wanted}
    column = spec["column"]
    found = {row[column] for history in agents.values() for row in history.values()}
    if values - found:
        note(f"column {column} never has the value {sorted(values - found)}")
    return lambda row: row[column] in values


def _score(pattern: Dict[str, Any], agents: Dict[str, History]
           ) -> Callable[[Dict[str, str]], Optional[float]]:
    """Number in one row: the place in ``order`` (1, 2, ...), else the cell as a number."""
    column = pattern["column"]
    order = {str(label): float(place) for place, label in enumerate(pattern.get("order") or (), 1)}

    def score(row: Dict[str, str]) -> Optional[float]:
        if order or not row[column]:
            return order.get(row[column])
        return number(row[column], column)

    skipped = sum(score(row) is None for history in agents.values() for row in history.values())
    if skipped:
        note(f"column {column}: {skipped} rows left out (empty, or not in 'order')")
    return score


def ever_share(agents: Dict[str, History], pattern: Dict[str, Any]) -> float:
    """Share of the agents with the value in at least one step."""
    test = _is(pattern, agents)
    return sum(any(map(test, history.values())) for history in agents.values()) / len(agents)


def median_spell(agents: Dict[str, History], pattern: Dict[str, Any]) -> Any:
    """Median rows a value lasts once it starts, or ``">N"`` when it lasts longer than seen.

    Only starts that the run shows count. A spell still going at the agent's last step is
    known to last at least that long, no more (Kaplan-Meier): it may end right there, so it
    says nothing about ending at that very length.
    """
    test = _is(pattern, agents)
    spells: List[Tuple[int, bool]] = []
    for history in agents.values():
        states = [test(history[step]) for step in sorted(history)]
        start = None
        for place, state in enumerate(states):
            if state and place and not states[place - 1]:
                start = place
            elif not state and start is not None:
                spells.append((place - start, True))
                start = None
        if start is not None:
            spells.append((len(states) - start, False))
    if not spells:
        return None
    lasting, length = Fraction(1), 0
    while at_risk := sum(size > length + 1 or (ended and size == length + 1)
                         for size, ended in spells):
        length += 1
        lasting *= 1 - Fraction(sum(ended and size == length for size, ended in spells),
                                at_risk)
        if 2 * lasting <= 1:
            return length
    return f">{length}"


def change_after(agents: Dict[str, History], pattern: Dict[str, Any]) -> Optional[float]:
    """Mean change of a rating from the step of an agent's first event to its next step."""
    event, score = _is(pattern["event"], agents), _score(pattern, agents)
    changes = []
    for history in agents.values():
        steps = sorted(history)
        first = next((place for place, step in enumerate(steps) if event(history[step])), None)
        if first is not None and first + 1 < len(steps):
            before, after = score(history[steps[first]]), score(history[steps[first + 1]])
            if before is not None and after is not None:
                changes.append(after - before)
    return sum(changes) / len(changes) if changes else None


def correlation(agents: Dict[str, History], pattern: Dict[str, Any]) -> Optional[float]:
    """Correlation, over all rows, of a rating with having the value (1) or not (0)."""
    test, score = _is(pattern["with"], agents), _score(pattern, agents)
    pairs = [(value, float(test(row))) for history in agents.values() for row in history.values()
             if (value := score(row)) is not None]
    if not pairs:
        return None
    means = [sum(side) / len(pairs) for side in zip(*pairs)]
    spread = [sum((pair[k] - means[k]) ** 2 for pair in pairs) for k in (0, 1)]
    if not all(spread):
        return None
    return (sum((x - means[0]) * (y - means[1]) for x, y in pairs)
            / (spread[0] * spread[1]) ** 0.5)


COMPUTE = {"ever_share": ever_share, "median_spell": median_spell,
           "change_after": change_after, "correlation": correlation}


# --- the report --------------------------------------------------------------

def place(value: Any, low: float, high: float) -> str:
    if isinstance(value, str):  # ">N": more than N, and the run cannot say how much more
        return "above" if float(value[1:]) >= high else "unknown"
    if value is None:
        return "unknown"
    return "below" if value < low else "above" if value > high else "inside"


def _line(measure: str, item: str, value: Any, limits: Optional[Tuple[float, float]] = None,
          basis: str = "") -> Dict[str, Any]:
    low, high = limits or ("", "")
    shown = "" if value is None else round(value, 4) if isinstance(value, float) else value
    return dict(zip(FIELDS[1:], (
        measure, item, shown,
        *(round(limit, 4) if limits else "" for limit in (low, high)),
        place(value, low, high) if limits else "", basis)))


def _middle(draws: Sequence[float]) -> Tuple[float, float]:
    """The range that holds the middle 95 percent of the draws."""
    cut = int(0.025 * len(draws))
    ordered = sorted(draws)
    return ordered[cut], ordered[-1 - cut]


def report(agents: Dict[str, History], action: str, group: Optional[str],
           patterns: Sequence[Dict[str, Any]]) -> Iterator[Dict[str, Any]]:
    rng = random.Random(0)
    steps = sorted({step for history in agents.values() for step in history})
    # The action of every agent of a step; an agent that left has none.
    taken = [{name: history[step][action] for name, history in agents.items()
              if step in history and history[step][action]} for step in steps]
    decisions = sum(map(len, taken))
    if not decisions:
        raise ValueError(f"column {action} is empty")
    yield _line("agents", "", len(agents))
    yield _line("decisions", "", decisions)
    yield _line("rows_without_action", "", sum(map(len, agents.values())) - decisions)

    pairs = [(sum(n * (n - 1) for n in Counter(step.values()).values()), len(step) * (len(step) - 1))
             for step in taken if len(step) > 1]
    if pairs:
        yield _line("same_action", "two agents in one step", sum(a / b for a, b in pairs) / len(pairs))

    actions = sorted({name for step in taken for name in step.values()})
    variety = [("paths", "different action sequences"),
               ("top_path_share", "agents on the commonest sequence"),
               *(("spread", f"{name}: times taken, standard deviation between agents") for name in actions)]

    def varied(deal: List[Dict[str, str]]) -> List[float]:
        own = [[step.get(name) for step in deal] for name in agents]
        found = Counter(map(tuple, own))
        return [len(found), max(found.values()) / len(agents),
                *(pstdev(path.count(name) for path in own) for name in actions)]

    def dealt(step: Dict[str, str]) -> Dict[str, str]:
        return dict(zip(step, rng.sample(list(step.values()), len(step))))

    draws = [varied([dealt(step) for step in taken]) for _ in range(DRAWS)]
    basis = f"each step's actions dealt out again, {DRAWS} times"
    for (measure, item), value, drawn in zip(variety, varied(taken), zip(*draws)):
        yield _line(measure, item, value, _middle(drawn), basis)

    did = {name: {step[name] for step in taken if name in step} for name in agents}
    for name in actions:
        yield _line("ever_share", name, sum(name in done for done in did.values()) / len(agents))

    if group:
        labels = [history[min(history)][group] for history in agents.values()]
        size = Counter(labels)

        def shares(order: Sequence[str]) -> Counter:
            return Counter((label, name) for label, done in zip(order, did.values()) for name in done)

        real, deals = shares(labels), [shares(rng.sample(labels, len(labels))) for _ in range(DRAWS)]
        for label in sorted(size):
            for name in actions:
                yield _line("ever_share_in_group", f"{group}={label} ({size[label]} agents): {name}",
                            real[label, name] / size[label],
                            _middle([deal[label, name] / size[label] for deal in deals]),
                            f"{group} dealt out again among the agents, {DRAWS} times")

    for pattern in patterns:
        value = COMPUTE[pattern["measure"]](agents, pattern)
        yield _line(f"pattern:{pattern['measure']}", pattern["name"], value,
                    tuple(pattern["range"]), pattern["source"])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("run_dirs", nargs="+", type=Path)
    parser.add_argument("--table", action="append", metavar="FILE",
                        help="table in each run folder; repeat it to add columns from another "
                             "table (default: the folder's *_governance_audit.csv)")
    parser.add_argument("--agent", default="agent_id", help="column (default: %(default)s)")
    parser.add_argument("--step", default="year", help="column (default: %(default)s)")
    parser.add_argument("--action", default="executed_skill", help="column (default: %(default)s)")
    parser.add_argument("--group", help="column that groups the agents, read at their first step")
    parser.add_argument("--patterns", type=Path, metavar="YAML", help="patterns and their ranges")
    args = parser.parse_args(argv)
    try:
        patterns = read_patterns(args.patterns) if args.patterns else []
        columns = {args.action, *([args.group] if args.group else []),
                   *(name for pattern in patterns for name in pattern_columns(pattern))}
        rows = []
        for run_dir in args.run_dirs:
            agents = read_run(run_dir, args.table, args.agent, args.step, sorted(columns))
            rows += [{"run": run_dir.as_posix(), **line}
                     for line in report(agents, args.action, args.group, patterns)]
        if args.patterns:
            digest = hashlib.sha256(args.patterns.read_bytes()).hexdigest()
            rows.append(dict(zip(FIELDS, ("", "patterns_file", args.patterns.name, digest))))
    except (OSError, ValueError, OverflowError, csv.Error, yaml.YAMLError) as exc:
        note(str(exc))
        return 2
    writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
