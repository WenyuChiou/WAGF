"""broker.tools.population_report: is the group of agents like people? Hand-made tables."""
from __future__ import annotations

import csv
import io
from textwrap import dedent

import pytest

from broker.tools.population_report import main, median_spell

HEAD = ("agent_id", "year", "executed_skill")


def write(path, head, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(head)
        writer.writerows(rows)


@pytest.fixture
def run(tmp_path, capsys):
    """Write one run folder's tables, run the tool, give (exit code, lines, stderr)."""
    def call(rows, *args, head=HEAD, patterns=None, log=None):
        folder = tmp_path / "run"
        folder.mkdir(exist_ok=True)
        write(folder / "farmer_governance_audit.csv", head, rows)
        if log:
            write(folder / "log.csv", *log)
        if patterns is not None:
            (tmp_path / "p.yaml").write_text(dedent(patterns), encoding="utf-8")
            args += ("--patterns", str(tmp_path / "p.yaml"))
        code = main([str(folder), *args])
        out, err = capsys.readouterr()
        return code, list(csv.DictReader(io.StringIO(out))), err
    return call


def pick(lines, measure, item=""):
    found = [line for line in lines if line["measure"] == measure and item in line["item"]]
    assert len(found) == 1, found
    return found[0]


def table(paths):
    """``{agent: "abc"}`` to rows, one letter per year; a space means no row."""
    return [(name, year, letter) for name, path in paths.items()
            for year, letter in enumerate(path, 1) if letter != " "]


def test_counts_and_shares(run):
    code, lines, _ = run(table({"A": "aab", "B": "aab", "C": "abb", "D": "aa "}))
    assert code == 0
    assert pick(lines, "agents")["value"] == "4"
    assert pick(lines, "decisions")["value"] == "11"
    assert pick(lines, "paths")["value"] == "3"
    assert pick(lines, "top_path_share")["value"] == "0.5"
    assert pick(lines, "ever_share", "b")["value"] == "0.75"
    # Year by year: all alike 1, 3 of 4 alike 1/2, all alike 1.
    assert float(pick(lines, "same_action")["value"]) == pytest.approx(2.5 / 3, abs=1e-4)


def test_spread_sees_lasting_differences_and_interchangeable_agents(run):
    lasting = {f"P{i}": "a" * 10 for i in range(10)} | {f"Q{i}": "b" * 10 for i in range(10)}
    _, lines, _ = run(table(lasting))
    assert pick(lines, "spread", "a:")["position"] == "above"
    assert pick(lines, "paths")["position"] == "below"
    taking_turns = {f"P{i}": "ab" * 5 for i in range(10)} | {f"Q{i}": "ba" * 5 for i in range(10)}
    _, lines, _ = run(table(taking_turns))
    assert pick(lines, "spread", "a:")["position"] == "below"


def test_group_shows_who_does_what(run):
    rows = [(f"{group}{i}", year, "pump" if group == "up" else "wait", group if year == 1 else "moved")
            for group in ("up", "down") for i in range(10) for year in (1, 2)]
    _, lines, _ = run(rows, "--group", "basin", head=(*HEAD, "basin"))
    up = pick(lines, "ever_share_in_group", "basin=up (10 agents): pump")
    assert (up["value"], up["position"]) == ("1.0", "above")
    assert pick(lines, "ever_share_in_group", "basin=down (10 agents): pump")["position"] == "below"


PATTERNS = """
    patterns:
      - {name: uptake, source: S1, measure: ever_share, column: executed_skill, value: [b, c], range: [0, 0.5]}
      - {name: kept, source: S2, measure: median_spell, column: held, value: true, range: [1, 2]}
      - {name: calmer, source: S3, measure: change_after, column: worry, order: [low, mid, high],
         event: {column: executed_skill, value: b}, range: [-2, -0.5]}
      - {name: link, source: S4, measure: correlation, column: worry, order: [low, mid, high],
         with: {column: executed_skill, value: b}, range: [0, 0.4]}
"""


def test_patterns_across_two_tables(run):
    acts = [("A", 1, "a"), ("A", 2, "b"), ("A", 3, "a"), ("B", 1, "b"), ("B", 2, "a"), ("B", 3, "a")]
    log = [("A", 1, "False", "low"), ("A", 2, "True", "high"), ("A", 3, "False", "low"),
           ("B", 1, "False", "high"), ("B", 2, "True", "mid"), ("B", 3, "False", "low")]
    code, lines, err = run(acts, "--table", "farmer_governance_audit.csv", "--table", "log.csv",
                           patterns=PATTERNS, log=(("agent_id", "year", "held", "worry"), log))
    assert code == 0
    got = {line["item"]: (line["value"], line["position"], line["basis"]) for line in lines
           if line["measure"].startswith("pattern:")}
    assert got["uptake"] == ("1.0", "above", "S1")
    assert got["kept"] == ("1", "inside", "S2")
    assert got["calmer"] == ("-1.5", "inside", "S3")  # A: high to low, B: high to mid
    # Ratings 1 3 1 3 2 1 against 0 1 0 1 0 0: (7/3) / sqrt(29/6 * 4/3).
    assert float(got["link"][0]) == pytest.approx(0.9191, abs=1e-4) and got["link"][1] == "above"
    assert "never has the value ['c']" in err
    assert len(pick(lines, "patterns_file")["value"]) == 64


def test_row_missing_from_the_later_table_is_empty_and_said(run):
    code, lines, err = run(
        table({"A": "ab", "B": "ab"}), "--table", "farmer_governance_audit.csv", "--table", "log.csv",
        log=(("agent_id", "year", "worry"), [("A", 1, 1), ("A", 2, 2), ("B", 1, 1)]),
        patterns="patterns: [{name: n, source: s, measure: correlation, column: worry,"
                 " with: {column: executed_skill, value: b}, range: [0, 1]}]")
    assert code == 0 and "1 rows have no match" in err and "1 rows left out" in err
    assert pick(lines, "pattern:correlation")["value"] == "1.0"


def spell(*paths):
    agents = {str(i): {year: {"x": letter} for year, letter in enumerate(path)}
              for i, path in enumerate(paths)}
    return median_spell(agents, {"column": "x", "value": "1"})


def test_median_spell():
    assert spell("0110", "0111", "0100") == 2
    assert spell("0111", "0011") == ">2"      # still going: at least 3 and 2 rows
    assert spell("0100", "0100", "0010", "0001", "0001") == 1
    assert spell("0110", "0011", "0011", "0011") == 2   # three that may end at 2 are not survivors
    assert spell("1110", "1000") is None      # the start is not in the run
    assert spell("0101", "0100") == 1         # two spells of one agent
    # Twelve spells of 1 to 12 rows and twelve of 15: exactly half are over after 12.
    assert spell(*("0" + "1" * n + "0" for n in [*range(1, 13), *[15] * 12])) == 12


def test_a_spell_longer_than_the_run_is_above_only_when_the_run_is_long_enough(run):
    text = ("patterns: [{{name: n, source: s, measure: median_spell, column: executed_skill,"
            " value: b, range: [1, {}]}}]")
    for high, position in ((2, "above"), (3, "unknown")):
        _, lines, _ = run(table({"A": "abbb", "B": "abbb"}), patterns=text.format(high))
        line = pick(lines, "pattern:median_spell")
        assert (line["value"], line["position"]) == (">2", position)


@pytest.mark.parametrize("pattern, message", [
    ("{name: n, source: s, measure: mean, column: x, value: 1, range: [0, 1]}", "measure must be"),
    ("{name: n, source: s, measure: ever_share, column: x, range: [0, 1]}", "takes the keys"),
    ("{name: n, source: s, measure: ever_share, column: x, value: 1, range: [1, 0]}", "[low, high]"),
    ("{name: n, source: '', measure: ever_share, column: x, value: 1, range: [0, 1]}", "source"),
    ("{name: n, source: s, measure: ever_share, column: x, value: 1, range: [0, 1]}", "no table has"),
    ("{name: n, source: s, measure: ever_share, column: [x], value: 1, range: [0, 1]}", "a name"),
    ("{name: n, source: s, measure: change_after, column: x, range: [0, 1],"
     " event: {column: [x], value: 1}}", "a name"),
    *(("{name: n, source: s, measure: correlation, column: x, range: [0, 1], order: " + order +
       ", with: {column: x, value: 1}}", "order must be") for order in ("low", "5", "[a, b, a]")),
])
def test_bad_patterns_exit_2(run, pattern, message):
    code, lines, err = run(table({"A": "ab"}), patterns=f"patterns: [{pattern}]")
    assert (code, lines) == (2, []) and message in err


def test_bad_tables_exit_2(run):
    assert run([("A", 1, "a"), ("A", 1, "b")])[0] == 2       # two rows for one agent and step
    assert run([("A", 1, "")])[0] == 2                       # no action anywhere
    assert run([("A", 1, "a")], "--step", "month")[0] == 2   # no such column
    assert run([("A", 1, "a")], "--table", "absent.csv")[0] == 2


@pytest.mark.parametrize("rows", [
    [("A", "nan", "a")], [("A", "", "a")], [("A", 1, "a"), ("B",)], [("", 1, "a")],
    [("A", 1, "a" * 200_000)],
])
def test_broken_rows_exit_2(run, rows):
    code, lines, err = run(rows)
    assert (code, lines) == (2, []) and err


@pytest.mark.parametrize("log", [
    [("A", 1, "nan"), ("A", 2, 1)],   # not a finite number
    [("A", 1, "inf"), ("A", 2, 1)],
    [("A", 1, "high"), ("A", 2, 1)],  # a label without an order
    [("A", 1, "1e200"), ("A", 2, 1)],  # too large to square
    [("a", 1, 1), ("a", 2, 2)],       # other agent names: no row matches
    [("A", 1, ""), ("A", 2, "")],     # nothing in the column
])
def test_a_rating_that_cannot_be_used_exits_2(run, log):
    code, lines, err = run(
        table({"A": "ab"}), "--table", "farmer_governance_audit.csv", "--table", "log.csv",
        log=(("agent_id", "year", "worry"), log),
        patterns="patterns: [{name: n, source: s, measure: correlation, column: worry,"
                 " with: {column: executed_skill, value: b}, range: [0, 1]}]")
    assert (code, lines) == (2, []) and err


def test_same_input_same_report(run):
    rows = table({"A": "abab", "B": "aabb", "C": "bbaa"})
    assert run(rows)[1] == run(rows)[1]
