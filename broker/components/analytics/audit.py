from datetime import datetime
from dataclasses import dataclass
import json
import csv
import os
import threading
from pathlib import Path
from typing import Dict, Any, List, Optional, Iterable, Tuple
from broker.utils.logging import setup_logger

logger = setup_logger(__name__)


# Bump when the CSV priority-key set changes. History: "1" covered the entire
# early versions despite >=3 unversioned column-set drifts (shadow_blocked
# added; the v21-era duplicate construct_completeness column, since fixed;
# key-gated world_* columns). "2" is the
# honest reset point: from here, broker/tests/test_audit_schema_golden.py
# pins the fieldname set to this constant — adding/removing/reordering a
# column without bumping fails CI, and every CSV gets a *.schema.json sidecar
# stamping the version that produced it.
AUDIT_SCHEMA_VERSION = "2"

# The version stamped instead of AUDIT_SCHEMA_VERSION when the CORRECTED column
# set is present (``audit.corrected_status_columns`` ON).
# under that flag `fallback_activated` keeps its name but answers a different
# question, `execution_path` is a new column and aborted steps gain rows — an
# analyst who reads "2" on such a CSV would apply the wrong contract. The base
# constant stays "2" because it pins the FLAG-OFF column set that
# broker/tests/test_audit_schema_golden.py freezes; the corrected set is a
# strict superset written only on request, so it gets its own number rather
# than moving the frozen one.
AUDIT_SCHEMA_VERSION_CORRECTED = "3"


def _git_commit_short() -> str:
    """Short git hash of the working tree, or 'unavailable'.

    Mirrors experiment_runner._collect_reproducibility_metadata git logic;
    duplicated (not imported) to keep audit.py free of a core->core import
    cycle.
    """
    try:
        import subprocess

        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, timeout=5
        ).decode().strip()
        return out[:12] or "unavailable"
    except Exception:
        return "unavailable"


def _framework_version() -> str:
    try:
        from broker import __version__

        return __version__
    except Exception:
        try:
            from importlib.metadata import version

            return version("broker")
        except Exception:
            return "unknown"


def audit_run_metadata() -> dict:
    """The version stamp embedded in audit_summary.json and JSONL metadata."""
    return {
        "framework_version": _framework_version(),
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "git_commit_short": _git_commit_short(),
    }


# -----------------------------------------------------------------------------
# Framework invariant enforcement — see broker/INVARIANTS.md (Invariant 2).
#
# Columns listed here carry semantic signals from the memory / cognitive /
# social pipelines. If ANY of them shows a single constant value across an
# entire experiment, the most likely cause is a pipeline leak where the
# upstream dict was never populated and the audit wrote a default placeholder
# masquerading as real data (as observed in multi-year flood runs).
#
# The minimum row count threshold avoids false positives on tiny sanity runs.
# -----------------------------------------------------------------------------

# Columns whose constancy is suspicious (and the placeholder value they tend
# to silently degrade to). Empty-string / False / 0.0 constants below are the
# ones that should have triggered an alarm in post-run validation.
_SUSPICIOUS_COLUMN_DEFAULTS: Dict[str, Tuple[Any, ...]] = {
    # Memory pipeline — see INVARIANTS.md Invariant 1 + 2.
    # "unobserved" (written under audit.corrected_status_columns when the
    # memory record carries no emotion/source key) is listed alongside the old
    # literals: naming the gap honestly must not also make it invisible to the
    # constancy sentinel that exists to catch exactly this pipeline leak.
    "mem_top_emotion": ("neutral", "unobserved", ""),
    "mem_top_source": ("personal", "unobserved", ""),
    "mem_surprise": (0.0, 0),
    "mem_cognitive_system": ("",),
    # Cognitive module — dormant in V1, should fire WARNING until V2 lands
    "cog_is_novel_state": (False,),
    "cog_surprise_value": (0.0, 0),
    "cog_margin_to_switch": (0.0, 0),
    "cog_system_mode": ("",),
    # Social pipeline — quieter but same failure pattern is possible
    "social_gossip_count": (0,),
    "social_network_density": (0.0, 0),
    # LLM cost plane. Absent from this map prior to cost tracking, which is the
    # DIRECT reason `prompt_tokens` sat at 0 across five releases and a
    # 3,000-test suite without one alarm: the seam that dropped the
    # measurement was invisible, and so was its result. A real-LLM corpus
    # whose every row reports zero tokens is the same failure shape as the
    # memory leak this detector was built for, and it is now the
    # same warning. (A `--model mock` corpus IS legitimately all-zero here and
    # will warn; that is correct — such a corpus carries no token data and
    # nothing should be averaged out of these columns.)
    #
    # WHICH of the five fire WHERE, because it is not all five everywhere.
    # `detect_audit_sentinels` skips a column absent from the rows, and
    # `accumulate_llm_stats` writes `prompt_tokens` / `response_tokens` /
    # `context_utilization` only when tokens were reported — so on precisely
    # the all-zero corpus these exist to catch, those three keys are ABSENT at
    # finalize and only the two seeded timing keys raise the alarm. The alarm
    # still fires, and the three are fully live on the CSV path
    # (`detect_audit_sentinels_in_csv`), where every column is present. Do not
    # read this map as proof that `prompt_tokens` is watched at finalize.
    "prompt_tokens": (0,),
    "response_tokens": (0,),
    "context_utilization": (0.0, 0),
    "llm_latency_ms": (0.0, 0),
    "tokens_per_second": (0.0, 0),
}

_SENTINEL_MIN_ROWS = 50  # fewer than this → skip (tiny sanity runs)

#: Stats keys the constancy sentinel watches that live NESTED under
#: ``trace["llm_stats"]`` rather than at the top level of a trace.
_NESTED_STAT_SENTINEL_KEYS = (
    "prompt_tokens", "response_tokens", "context_utilization",
    "llm_latency_ms", "tokens_per_second",
)


def _sentinel_scan_rows(traces: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Traces, with the watched ``llm_stats`` keys lifted to the top level.

    ``detect_audit_sentinels`` reads ``row.get(column)``, and on a TRACE the
    token/cost columns are one level down. Registering them in
    ``_SUSPICIOUS_COLUMN_DEFAULTS`` without this would add five entries that
    can never fire on a live run and would look, to the next reader, exactly
    like coverage — the same "wired but dead" shape as the bug the columns
    were added to fix. The CSV path (``detect_audit_sentinels_in_csv``) needs
    no lifting: there they are already flat columns.

    Shallow copies; the traces themselves are about to be serialised and must
    not be mutated.
    """
    lifted: List[Dict[str, Any]] = []
    for trace in traces:
        stats = trace.get("llm_stats")
        if not isinstance(stats, dict):
            lifted.append(trace)
            continue
        row = dict(trace)
        for key in _NESTED_STAT_SENTINEL_KEYS:
            if key in stats:
                row[key] = stats[key]
        lifted.append(row)
    return lifted


def detect_audit_sentinels(
    rows: Iterable[Dict[str, Any]],
    columns: Optional[Dict[str, Tuple[Any, ...]]] = None,
    min_rows: int = _SENTINEL_MIN_ROWS,
) -> List[str]:
    """Scan audit rows for columns that appear to be silently masking absent data.

    Returns a list of human-readable warning strings, ONE per suspect column.
    Empty list means no suspects found. Safe to call on any list of audit
    dicts (from live run OR post-hoc CSV re-read).

    A column is flagged when:
        (a) we have at least ``min_rows`` observations, AND
        (b) every row has the same value, AND
        (c) that value matches a known placeholder default.

    This function intentionally does NOT raise — callers decide whether a
    warning is a hard-fail (CI test) or soft-warn (production finalize).
    """
    columns_map = columns or _SUSPICIOUS_COLUMN_DEFAULTS
    rows_list = list(rows)
    if len(rows_list) < min_rows:
        return []

    warnings: List[str] = []
    for column, placeholders in columns_map.items():
        values = {row.get(column) for row in rows_list if column in row}
        if not values:
            continue
        if len(values) == 1:
            only_value = next(iter(values))
            if only_value in placeholders:
                warnings.append(
                    f"[AuditInvariant] Column '{column}' is constant "
                    f"({only_value!r}) across {len(rows_list)} rows — likely "
                    f"pipeline leak (upstream never populated, audit wrote "
                    f"placeholder default). See broker/INVARIANTS.md Invariant 2."
                )
    return warnings


def _coerce_cell(value: Any) -> Any:
    """A CSV cell as the typed value the placeholder tables are written in.

    Numbers and booleans only; anything else is returned untouched, so a real
    string column ("", "neutral", "unobserved") still compares as itself.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text in ("True", "False"):
        return text == "True"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return value


def detect_audit_sentinels_in_csv(csv_path: str, min_rows: int = _SENTINEL_MIN_ROWS) -> List[str]:
    """Convenience wrapper: read a *.csv and run detect_audit_sentinels on its rows.

    Usage: post-hoc triage of an experiment CSV to see if it matches the
    2026-04-19 failure pattern. Requires pandas if available, falls back to
    csv.DictReader.
    """
    try:
        import pandas as pd  # type: ignore

        df = pd.read_csv(csv_path, encoding="utf-8-sig")
        rows = df.to_dict(orient="records")
    except Exception:
        # csv.DictReader yields STRINGS, and the placeholders in
        # `_SUSPICIOUS_COLUMN_DEFAULTS` are typed (0, 0.0, False), so
        # `"0" in (0,)` is False and every numeric entry in the map was dead on
        # this branch — `mem_surprise`, `social_gossip_count`,
        # `cog_surprise_value` and the whole cost plane. The pandas branch
        # type-infers and never showed it, so the detector looked fine on the
        # machine it was written on and was inert on any machine without
        # pandas. Coercing here fixes every NUMERIC entry at once — not full
        # parity between the branches: pandas reads an all-empty string column
        # as NaN, which matches no placeholder, so the pandas branch still
        # misses the all-"" case that the coerced fallback now catches.
        with open(csv_path, newline="", encoding="utf-8-sig") as fh:
            rows = [
                {key: _coerce_cell(value) for key, value in row.items()}
                for row in csv.DictReader(fh)
            ]
    return detect_audit_sentinels(rows, min_rows=min_rows)


#: Statuses marking a row as a step that produced no decision. ``ABORTED`` is
#: the parse-failure sentinel written by ``SkillBrokerEngine``;
#: ``ABORTED_EXCEPTION`` is the F1 sentinel written by
#: ``ExperimentRunner._write_aborted_trace`` when a step raised.
#:
#: This is the ONLY signal ``audit_coverage`` reads, because ``status`` is the
#: only one of the two that reaches the CSV. ``decision_source`` lives in the
#: JSONL trace and ``trace_to_csv_row`` never emits a column for it (P1a-2), so
#: a coverage count keyed on it would have been dead code on every real corpus.
#: The consequence is stated in ``docs/AUDIT_SCHEMA.md``: with the
#: corrected-columns flag OFF the F1 exception sentinel's ``status`` cell reads
#: ``UNKNOWN``, and those rows cannot be counted from the CSV at all — count
#: them from ``raw/*_traces.jsonl`` (``decision_source == "exception"``).
_ABORTED_STATUSES = ("ABORTED", "ABORTED_EXCEPTION")

#: What ``audit_aborted_rows`` was counted from, recorded in the coverage block
#: so a reader never has to guess whether a zero means "no aborted steps" or
#: "aborted steps this plane cannot see".
_ABORTED_ROWS_SOURCE = "csv_status_column"


def _row_is_aborted(row: Dict[str, Any]) -> bool:
    """True when this CSV row is a no-decision sentinel."""
    return str(row.get("status", "") or "").upper() in _ABORTED_STATUSES


def _coverage_for_rows(
    rows: List[Dict[str, Any]],
    expected_rows: Optional[int],
    expected_agents: Optional[int],
    expected_years: Optional[int],
) -> Dict[str, Any]:
    """Coverage numbers for one already-read set of rows. Never raises."""
    from collections import Counter

    total = len(rows)
    agents = {str(r.get("agent_id", "")) for r in rows if r.get("agent_id")}
    years = {str(r.get("year", "")) for r in rows if r.get("year")}
    aborted = sum(1 for r in rows if _row_is_aborted(r))
    grid = len(agents) * len(years)

    # The CONFIGURED grid, from what the caller asked the run to produce —
    # never from the rows themselves. Deriving the expectation from observed
    # rows is the P0 defect this replaces: a run truncated at year 9 of 13
    # shows a 9-year observed grid and reports nothing missing.
    if isinstance(expected_agents, int) and isinstance(expected_years, int):
        configured_grid: Optional[int] = expected_agents * expected_years
    elif isinstance(expected_rows, int):
        configured_grid = expected_rows
    else:
        configured_grid = None

    layers = Counter(str(r.get("parse_layer", "") or "(none)") for r in rows)
    digit = sum(n for layer, n in layers.items() if "digit" in layer.lower())
    # Substring, not an exact "default" key: the parser
    # names its last-resort layer variously ("default", "default_fallback",
    # "layer4_default"), and an exact match silently reported 0.0 for all of
    # them. NOTE this counts PARSE-layer defaults only — a governance
    # REJECTED -> registry-default substitution is not a parse layer at all and
    # never appears here; read `execution_path == "rejected_default"` for that.
    default = sum(n for layer, n in layers.items() if "default" in layer.lower())

    return {
        "audit_rows": total,
        "audit_aborted_rows": aborted,
        "audit_agents": len(agents),
        "audit_years": len(years),
        "audit_grid_rows": grid,
        "audit_rows_missing_vs_grid": grid - total,
        "expected_rows": expected_rows,
        "expected_agents": expected_agents,
        "expected_years": expected_years,
        "configured_grid_rows": configured_grid,
        "audit_rows_missing_vs_configured_grid": (
            configured_grid - total if isinstance(configured_grid, int) else None
        ),
        "parse_layer_distribution": dict(sorted(layers.items())),
        "parse_layer_digit_share": round(digit / total, 4) if total else 0.0,
        "parse_layer_default_share": round(default / total, 4) if total else 0.0,
    }


def _as_per_file_expectation(value, stem: str, n_files: int):
    """Pull one CSV's share out of a total-or-per-agent-type expectation.

    A mapping is keyed by agent type (the CSV stem minus ``_governance_audit``),
    which is what ``ExperimentRunner`` can actually compute per type. An ``int``
    is a TOTAL across every audit CSV in the directory, so it applies to a
    single file only when that file is the whole run — with two agent types it
    says nothing about either, and ``None`` is the honest answer rather than
    half a number attached to a name.
    """
    if isinstance(value, dict):
        return value.get(stem)
    if isinstance(value, int) and n_files == 1:
        return value
    return None


def _unmatched_expectation_keys(stems, *expectations) -> List[str]:
    """Expectation-mapping keys that name no audit CSV in this directory.

    P2-1: ``_as_per_file_expectation`` returns ``None`` for a key that matches
    no stem, and ``None`` is also what "no expectation was supplied" looks
    like — so an expectation keyed ``"households"`` against a
    ``household_governance_audit.csv`` produced a coverage block reading "not
    measured" with nothing anywhere saying the caller HAD measured it and the
    name simply did not line up.
    """
    known = set(stems)
    unmatched: set = set()
    for value in expectations:
        if isinstance(value, dict):
            unmatched.update(str(k) for k in value if str(k) not in known)
    return sorted(unmatched)


#: Final statuses of a decision that was still rejected after its last retry.
_RETRY_EXHAUSTED_STATUSES = ("REJECTED", "REJECTED_FALLBACK")


def audit_resolution_counts(output_dir) -> Dict[str, Any]:
    """How often decisions needed more than one call, from the finished audit CSV(s).

    Read-only; never raises; ``{}`` when no audit CSV can be read. Counts, over all rows:

    - ``parse_failure_rows``: rows where the first reply did not parse (``format_retries`` > 0),
      the parser fell to its last-resort default layer, or no decision came out (status
      ``ABORTED``). ``parse_failure_unrecovered_rows`` is the ``ABORTED`` ones: the format
      retry did not help either.
    - ``retry_exhausted_rows``: rows whose final status is ``REJECTED`` or ``REJECTED_FALLBACK``,
      that is, still rejected by the rules after the last governance retry.
    - the matching rates over ``rows`` (None when there are no rows).
    """
    import csv

    try:
        paths = sorted(Path(output_dir).glob("*_governance_audit.csv"))
    except OSError:
        return {}
    rows = parse_failed = unrecovered = exhausted = recovered_by_retry = default_layer = 0
    format_retries_total = 0
    read_any = False
    for path in paths:
        try:
            with path.open(newline="", encoding="utf-8", errors="replace") as fh:
                for row in csv.DictReader(fh):
                    read_any = True
                    rows += 1
                    status = str(row.get("status", "") or "").upper()
                    try:
                        fmt = int(float(row.get("format_retries", 0) or 0))
                    except (TypeError, ValueError):
                        fmt = 0
                    is_default = "default" in str(row.get("parse_layer", "") or "").lower()
                    is_aborted = status == "ABORTED"
                    format_retries_total += max(fmt, 0)
                    recovered_by_retry += 1 if fmt > 0 and not is_aborted else 0
                    default_layer += 1 if is_default else 0
                    unrecovered += 1 if is_aborted else 0
                    parse_failed += 1 if (fmt > 0 or is_default or is_aborted) else 0
                    exhausted += 1 if status in _RETRY_EXHAUSTED_STATUSES else 0
        except (OSError, csv.Error):
            continue
    if not read_any:
        return {}

    def rate(n: int) -> Optional[float]:
        return round(n / rows, 4) if rows else None

    return {
        "rows": rows,
        "parse_failure_rows": parse_failed,
        "parse_failure_rate": rate(parse_failed),
        "parse_failure_recovered_by_format_retry_rows": recovered_by_retry,
        "parse_failure_unrecovered_rows": unrecovered,
        "parse_default_layer_rows": default_layer,
        "format_retries_total": format_retries_total,
        "retry_exhausted_rows": exhausted,
        "retry_exhausted_rate": rate(exhausted),
    }


def audit_coverage(
    output_dir,
    expected_rows=None,
    expected_agents=None,
    expected_years: Optional[int] = None,
) -> Dict[str, Any]:
    """Row-count and parse-layer coverage for a finished run's audit CSV(s).

    Read-only over ``<output_dir>/*_governance_audit.csv``; never raises and
    never writes. Returns ``{}`` when no audit CSV is present or readable.
    Consumed by ``broker.core.run_integrity.record_run_integrity`` (which
    embeds it in ``run_integrity.json``) and by
    ``broker.tools.readiness_report``.

    ``expected_rows`` / ``expected_agents`` accept either an ``int`` (the total
    across the whole run) or a mapping keyed by agent type, so a multi-type run
    gets a per-CSV expectation instead of one pooled number.
    ``expected_years`` is the configured iteration count and applies to every
    agent type alike.

    What the keys answer, and why each is here:

    - ``audit_rows`` / ``audit_aborted_rows`` — total rows, and how many are
      no-decision sentinels. Counting sentinels IN the total is the point: a
      parse failure must occupy a row, not vanish from the denominator.
      ``audit_aborted_rows_source`` names the column the count came from
      (``status``), because on a flag-OFF corpus the F1 exception sentinel's
      ``status`` cell reads ``UNKNOWN`` and is therefore NOT counted here —
      those rows are visible only in ``raw/*_traces.jsonl``.
    - ``audit_agents`` / ``audit_years`` / ``audit_grid_rows`` — the OBSERVED
      agent x year grid; ``audit_rows_missing_vs_grid`` is grid minus rows.
      This pair can only ever catch holes INSIDE what was observed: a run cut
      short at year 9 of 13 observes a 9-year grid and reports nothing
      missing, which is why the configured pair below exists.
    - ``expected_rows`` / ``expected_agents`` / ``expected_years`` /
      ``configured_grid_rows`` / ``audit_rows_missing_vs_configured_grid`` —
      the same arithmetic against what the RUNNER was configured to produce,
      so a truncated run is visible. All ``None`` when no caller supplied an
      expectation: a guessed expectation would raise a false alarm on exactly
      the runs this exists to certify.
      A POSITIVE missing count is not automatically a defect — a domain where
      agents leave the active set (a relocated flood household) legitimately
      produces fewer rows. It is a number to explain, not a verdict, and this
      function deliberately does NOT subtract exits on the domain's behalf.
      (W1: a separate ``row_count_conserved`` boolean used to sit here. It was
      removed — it restated ``audit_rows_missing_vs_configured_grid == 0``
      while dropping the caveat above, so a legitimate agent exit read as a
      bare ``False`` that looked like a verdict.)
    - ``audit_expectation_unmatched_keys`` — expectation keys that matched no
      audit CSV in this directory. Present only when there are some. Without
      it, an expectation keyed ``"households"`` against a
      ``household_governance_audit.csv`` silently produces "not measured".
    - ``parse_layer_distribution`` / ``parse_layer_digit_share`` /
      ``parse_layer_default_share`` — how the decisions were actually
      extracted. A high digit share means the model mostly emitted a bare
      option number rather than reasoned output; a non-zero ``default`` share
      means the PARSER gave up and the registry default stood in for a
      decision the model never made. Both change what the run's action
      distribution means, and neither is visible in an aggregate rate.
    - ``audit_coverage_by_file`` — the same block per CSV, keyed by file stem,
      because pooling two agent types into one agent x year grid multiplies
      households by farmer-years and reports a fictional expectation.
    - ``audit_corrected_status_columns`` — whether the CSVs carry the
      corrected column set, detected from the header rather than the config.
    """
    output_dir = Path(output_dir)
    try:
        csv_paths = sorted(output_dir.glob("*_governance_audit.csv"))
    except OSError as exc:
        logger.warning(
            "[AuditCoverage] cannot list %s (%s) — coverage unavailable; an "
            "empty coverage block means 'not measured', not 'nothing missing'.",
            output_dir, exc,
        )
        return {}
    if not csv_paths:
        # Loud on purpose. A finished run with no audit CSV is either a real
        # failure or a caller that ran this BEFORE audit_writer.finalize();
        # both used to look identical to "coverage is fine".
        logger.warning(
            "[AuditCoverage] no *_governance_audit.csv under %s — coverage not "
            "computed. If this is a finished run, check that "
            "audit_writer.finalize() ran before this call.",
            output_dir,
        )
        return {}

    rows_by_stem: Dict[str, List[Dict[str, Any]]] = {}
    all_rows: List[Dict[str, Any]] = []
    corrected = False
    errors: List[str] = []
    for path in csv_paths:
        stem = path.name[: -len("_governance_audit.csv")]
        try:
            with open(path, "r", newline="", encoding="utf-8-sig") as fh:
                reader = csv.DictReader(fh)
                file_rows = list(reader)
                if reader.fieldnames and "execution_path" in reader.fieldnames:
                    corrected = True
        except (OSError, csv.Error, UnicodeDecodeError) as exc:
            # W3: a skipped file used to leave a PLAUSIBLE smaller number with
            # no trace of why. Say which file and why, and record it in the
            # returned block so a consumer can tell a real zero from an
            # unreadable file.
            logger.warning(
                "[AuditCoverage] skipping unreadable audit CSV %s (%s) — the "
                "coverage numbers below EXCLUDE it.", path, exc,
            )
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
            continue
        if not file_rows:
            continue
        all_rows.extend(file_rows)
        rows_by_stem[stem] = file_rows

    # Per-file blocks are built after the whole directory is known, because
    # whether an int expectation applies to a given file depends on how many
    # files there turned out to be.
    n_files = len(rows_by_stem)
    per_file: Dict[str, Dict[str, Any]] = {
        stem: _coverage_for_rows(
            file_rows,
            _as_per_file_expectation(expected_rows, stem, n_files),
            _as_per_file_expectation(expected_agents, stem, n_files),
            expected_years if isinstance(expected_years, int) else None,
        )
        for stem, file_rows in rows_by_stem.items()
    }

    if not all_rows:
        if errors:
            logger.warning(
                "[AuditCoverage] every audit CSV under %s was unreadable — "
                "coverage unavailable.", output_dir,
            )
        return {}

    # Totals. An int expectation is a whole-run total and applies here; a
    # per-agent-type mapping is summed so the total is stated in the same
    # terms. Where the caller gave neither, the totals stay None.
    def _total(value):
        if isinstance(value, int):
            return value
        if isinstance(value, dict):
            nums = [v for v in value.values() if isinstance(v, int)]
            return sum(nums) if nums else None
        return None

    total_expected_rows = _total(expected_rows)
    total_expected_agents = _total(expected_agents)
    coverage = _coverage_for_rows(
        all_rows, total_expected_rows, total_expected_agents,
        expected_years if isinstance(expected_years, int) else None,
    )
    if len(per_file) > 1:
        # Pooling agent types into one grid is exactly the P2b defect: the
        # observed cross-product multiplies every agent by every OTHER type's
        # years, so `audit_grid_rows` above is not an expectation any run could
        # meet. Say so, and point the reader at the per-file block.
        coverage["audit_grid_pooled_across_agent_types"] = True
    coverage["audit_csv_files"] = sorted(per_file)
    coverage["audit_coverage_by_file"] = per_file
    coverage["audit_corrected_status_columns"] = corrected
    coverage["audit_aborted_rows_source"] = _ABORTED_ROWS_SOURCE
    unmatched = _unmatched_expectation_keys(
        per_file, expected_rows, expected_agents
    )
    if unmatched:
        logger.warning(
            "[AuditCoverage] expectation key(s) %s match no audit CSV under "
            "%s (files present: %s) — their expectations were NOT applied, and "
            "the affected coverage numbers read 'not measured' rather than "
            "'nothing missing'.",
            unmatched, output_dir, sorted(per_file),
        )
        coverage["audit_expectation_unmatched_keys"] = unmatched
    if errors:
        coverage["audit_coverage_errors"] = errors
    return coverage


@dataclass
class AuditConfig:
    """Configuration for audit writing."""
    output_dir: str
    experiment_name: str = "simulation"
    log_level: str = "full"  # full, summary, errors_only
    clear_existing_traces: bool = True
    # Write validator_health.csv (header only) even when no
    # rule ran. Off by default so case runners write the same files as before;
    # python -m broker.run turns it on.
    always_write_validator_health: bool = False


_CONSTRUCT_SUFFIXES = ("_LABEL", "_UTIL", "_GAP", "_IMPACT", "_APPETITE")


def _sanitize_text(val: Any) -> Any:
    """Sanitize text for CSV compatibility (strip newlines)."""
    if not isinstance(val, str):
        return val
    return val.replace('\n', ' ').replace('\r', ' ').strip()


def trace_to_csv_row(t: Dict[str, Any]) -> Dict[str, Any]:
    """Convert a single audit trace dict to a flat CSV row dict.

    Extracted as a module-level function (Phase 6G, 2026-05-15) so the
    `broker.tools.recover_csv_from_jsonl` CLI can reuse the exact same
    row schema as the live audit writer's `_export_csv` method. Single
    source of truth for trace → row mapping.
    """
    # 1. Base identity and timing
    row = {
        "step_id": t.get("step_id"),
        "year": t.get("year"),
        "timestamp": t.get("timestamp"),
        "agent_id": t.get("agent_id"),
        "status": (t.get("approved_skill") or {}).get("status", "UNKNOWN"),
        "retry_count": t.get("retry_count", 0),
        "validated": t.get("validated", True),
    }

    # 1.5. LLM-level retry info (for empty response tracking)
    llm_stats = t.get("llm_stats") or {}
    row["llm_retries"] = llm_stats.get("llm_retries", t.get("llm_retries", 0))
    row["llm_success"] = llm_stats.get("llm_success", t.get("llm_success", True))

    # 1.5b. R5-C: Token monitoring. These four describe the LAST attempt of the
    # decision that reported tokens — see `accumulate_llm_stats` in
    # broker/utils/llm_utils.py for why per-call and not a running sum.
    row["prompt_tokens"] = llm_stats.get("prompt_tokens", 0)
    row["response_tokens"] = llm_stats.get("response_tokens", 0)
    row["num_ctx"] = llm_stats.get("num_ctx", 0)
    row["context_utilization"] = llm_stats.get("context_utilization", 0.0)

    # 1.5c. Cost/latency instrumentation, KEY-GATED the same way
    # every additive column in this function is: a trace whose stats dict lacks
    # the key derives no column, so legacy JSONL replayed through
    # `recover_csv_from_jsonl` reproduces its original column set exactly.
    # `llm_calls_total` counts every provider attempt behind the row (format
    # retries, governance retries, the advisory call, and the empty-content
    # retries inside one llm_invoke); `llm_calls` counts llm_invoke CALLS and
    # is flag-gated, so the two differ on any decision whose provider retried
    # internally. `llm_latency_ms` / `tokens_per_second` are the LAST attempt's
    # and read 0.0 when the invoke path reported no timing (mock model, rule
    # decider) — that is "not measured", not "instant".
    for _k in ("prompt_tokens_total", "response_tokens_total",
               "llm_calls_total", "llm_latency_ms", "tokens_per_second"):
        if _k in llm_stats:
            row[_k] = llm_stats.get(_k)

    # 1.6. Structural fault tracking (format/parsing issues fixed by retry)
    row["format_retries"] = t.get("format_retries", 0)

    # 2. Skill Logic (Proposed vs Approved)
    skill_prop = t.get("skill_proposal") or {}
    appr_skill = t.get("approved_skill") or {}
    row["proposed_skill"] = skill_prop.get("skill_name")
    row["final_skill"] = appr_skill.get("skill_name")
    row["parsing_warnings"] = "|".join(skill_prop.get("parsing_warnings", []) or [])
    row["raw_output"] = skill_prop.get("raw_output", t.get("raw_output", ""))

    # 2.5. Parse Quality Metrics
    row["parse_layer"] = skill_prop.get("parse_layer", "")
    row["parse_confidence"] = skill_prop.get("parse_confidence", 0.0)
    row["construct_completeness"] = skill_prop.get("construct_completeness", 0.0)

    # 2.6. Fallback Indicator.
    # Source of truth for fallback is the trace's top-level `fallback_activated`
    # field (set by retry_loop on REJECTED_FALLBACK termination); we only fall
    # back to status-string inference when the field is absent (older traces).
    if "fallback_activated" in t:
        row["fallback_activated"] = bool(t["fallback_activated"])
    else:
        status_value = row["status"]
        row["fallback_activated"] = status_value in (
            "FALLBACK", "fallback", "MODIFIED", "REJECTED_FALLBACK"
        )

    # 2.7. EXECUTED-stage truth columns, key-gated. Only
    # traces produced with global_config.audit.executed_skill_columns ON carry
    # these keys; fieldnames derive from row keys, so legacy/flag-OFF traces
    # keep the frozen column set byte-identical. Closes the REJECTED-row gap:
    # final_skill records the BLOCKED proposal while the registry default
    # skill actually executed (and plain-REJECTED rows keep
    # fallback_activated=False — only REJECTED_FALLBACK sets it).
    if "executed_skill" in t:
        row["executed_skill"] = t.get("executed_skill")
        row["executed_via_fallback"] = bool(t.get("executed_via_fallback"))

    # 2.7a. `execution_path`, key-gated the same way — present only on
    # traces produced with global_config.audit.corrected_status_columns ON.
    # It names the remap rule behind `executed_skill` (approved /
    # approved_no_engine / rejected_default / rejected_proposal /
    # no_worse_than_default / fallback / aborted / not_executed / unknown) so
    # the deterministic status -> executed
    # mapping is stated in the row rather than reconstructed from the run's
    # governance policy.
    if "execution_path" in t:
        row["execution_path"] = t.get("execution_path")
    if "execution_success" in t:
        row["execution_success"] = t.get("execution_success")
    # 2.7a'. Key-gated like execution_path. Present only when the
    # default skill that ran after the retries were exhausted was projected
    # (the coupled model declares feasibility bounds): the breached bound names
    # joined by ";", "" when the default passes.
    if "projection_default_breach" in t:
        row["projection_default_breach"] = t.get("projection_default_breach", "")
    # True when the agent's last proposal ran in place of
    # a default that breaches too, because it projects no worse; False when the
    # default ran. Present on the same rows as projection_default_breach.
    if "projection_kept_proposal" in t:
        row["projection_kept_proposal"] = t.get("projection_kept_proposal")

    # 2.7b. P0-1a: FIRST-ATTEMPT proposal columns, key-gated the same way. Only
    # traces produced with global_config.audit.initial_proposal_columns ON carry
    # these keys, so legacy/flag-OFF traces keep the frozen column set
    # byte-identical. Closes the proposal-stage gap: skill_proposal is
    # reassigned on every governance retry, so proposed_skill records the LAST
    # attempt and compares equal to final_skill on 100% of shipped rows.
    if "initial_skill" in t:
        row["initial_skill"] = t.get("initial_skill")
        row["initial_labels"] = t.get("initial_labels", "")
        row["attempt_skills"] = t.get("attempt_skills", "")
    # Appraisal-drift columns (same initial_proposal_columns gate; key-gated
    # so traces written before they existed keep their column set).
    if "final_labels" in t:
        row["final_labels"] = t.get("final_labels", "")
        row["appraisal_drift"] = t.get("appraisal_drift", "")
        row["appraisal_drifted"] = t.get("appraisal_drifted", False)
    # Feasible set per failed attempt (governance.feasible_set_feedback).
    if "feasible_by_attempt" in t:
        row["feasible_by_attempt"] = t.get("feasible_by_attempt", "")
    # Per-attempt labels and ERROR rule ids, in step with attempt_skills
    # (audit.attempt_columns). Key-gated like the columns above.
    if "attempt_labels" in t:
        row["attempt_labels"] = t.get("attempt_labels", "")
        row["attempt_failed_rules"] = t.get("attempt_failed_rules", "")
        row["appraisal_relabeled"] = t.get("appraisal_relabeled", False)
    # Rules set to off / told that the first and the last attempt broke
    # (governance.rule_modes). Key-gated like the columns above.
    if "unenforced_rules_broken_first" in t:
        row["unenforced_rules_broken_first"] = t["unenforced_rules_broken_first"]
        row["unenforced_rules_broken_last"] = t.get("unenforced_rules_broken_last", "")
    # Per-attempt numbers.
    if "attempt_magnitudes" in t:
        row["initial_magnitude"] = t.get("initial_magnitude", "")
        row["attempt_magnitudes"] = t.get("attempt_magnitudes", "")
    # Agent-state columns (audit.state_columns): one state_<key> column per
    # key the config lists. Key-gated by the trace key itself.
    if isinstance(t.get("audit_state"), dict):
        for _sk, _sv in t["audit_state"].items():
            row[f"state_{_sk}"] = _sv

    # 2.7c. P0-1c: ADVISORY columns, key-gated the same way. Present only when
    # global_config.audit.advise_columns is ON. `advisory_llm_calls` and the
    # `llm_calls` total below are what make sample-matching between the advise and
    # placebo arms a measured fact rather than a Methods assertion.
    if "advise_mode" in t:
        for _k in ("advise_mode", "advisory_fired", "advisory_llm_calls",
                   "advisory_rules", "advisory_skill_before", "advisory_skill_after",
                   "advisory_changed_action", "advisory_parse_failed",
                   "advisory_reports_shown", "advisory_prompt_chars",
                   "post_advice_rules"):
            row[_k] = t.get(_k)
    if "llm_calls" in llm_stats:
        row["llm_calls"] = llm_stats.get("llm_calls")

    # 2.7d. SOFT-RULE columns, key-gated the same way. Present only when
    # global_config.governance.advise_mode is `record` or `feedback`.
    # `advise_findings` names the WARNING rules that fired; `advise_shown` says
    # whether the model was actually told about them. Without the second column
    # a reader cannot distinguish "advice had no effect" from "advice was never
    # delivered" — the two readings the published corpus could not separate.
    if "advise_findings" in t:
        for _k in ("soft_advise_mode", "advise_findings", "advise_shown",
                   "advise_reports_shown", "advise_skill_before",
                   "advise_skill_after", "advise_executed_stage",
                   "advise_parse_failed", "advise_post_validation_invalid",
                   "advise_post_validation_rules", "soft_findings_unidentified"):
            row[_k] = t.get(_k)

    # 2.7e. GROUNDING columns, key-gated the same way. Present only when
    # the active governance profile declares a world-grounded rule (or the
    # operator forces them on). Splits the rules that fired by whether their
    # antecedent read simulator state or a label the model wrote itself.
    if "rules_world_grounded" in t:
        row["rules_world_grounded"] = t.get("rules_world_grounded", "")
        row["rules_self_report"] = t.get("rules_self_report", "")

    # 2.7f. DECIDER columns, key-gated the same way. Present only when
    # some agent type in the active config declares a decider other than
    # `llm` (or the operator forces them on). `decider` names what produced
    # the decision; `decider_path` names which way that thing went, which
    # differs from the name only for a hybrid — and for a hybrid it is the
    # difference between a readable arm and an unreadable one.
    if "decider" in t:
        row["decider"] = t.get("decider", "")
        row["decider_path"] = t.get("decider_path", "")

    # 2.8. PROPOSED-parameter columns, key-gated. _audit_helpers emits
    # top-level proposed_param_<name> keys ONLY when global_config.audit.param_columns
    # is ON and the proposal carries setpoints; surface them into the row so
    # compute_csv_fieldnames derives the columns. Flag-OFF / frozen traces carry no
    # such key -> no column -> byte-identical. Shared with the recovery CLI
    # (Invariant 2), so a recovered CSV matches the live one.
    for _k, _v in t.items():
        if isinstance(_k, str) and _k.startswith("proposed_param_"):
            row[_k] = _v

    # 3. Reasoning (TP/CP Appraisal + Audits)
    reasoning = skill_prop.get("reasoning", {})
    if isinstance(reasoning, dict):
        for k, v in reasoning.items():
            if k == "demographic_audit" and isinstance(v, dict):
                # Flatten Demographic Audit
                row["demo_score"] = v.get("score", 0.0)
                row["demo_anchors"] = "|".join(v.get("cited_anchors", []))
            elif k.lower() == "appraisal":
                 # PROMOTE Appraisal to top level for CSV visibility
                 row["appraisal"] = v
            else:
                row[f"reason_{k.lower()}"] = v
    else:
        row["reason_text"] = str(reasoning)

    # 4. Validation Details (Which rule triggered)
    issues = t.get("validation_issues", [])
    if issues:
        row["failed_rules"] = "|".join([str(i.get('rule_id', 'Unknown')) for i in issues])
        row["error_messages"] = "|".join(["; ".join(i.get('errors', [])) for i in issues])
    else:
        row["failed_rules"] = ""
        row["error_messages"] = ""

    # 4b. Warning Details (Non-blocking governance observations)
    warnings_list = t.get("validation_warnings_list", [])
    if warnings_list:
        row["warning_rules"] = "|".join([str(w.get('rule_id', 'Unknown')) for w in warnings_list])
        row["warning_messages"] = "|".join(["; ".join(w.get('warnings', [])) for w in warnings_list])
    else:
        row["warning_rules"] = ""
        row["warning_messages"] = ""

    # 4c. Shadow-blocked rules (W5: would-block under active mode,
    # recorded non-blocking under shadow mode)
    shadow_list = t.get("shadow_blocked", [])
    if shadow_list:
        row["shadow_blocked"] = "|".join([str(s.get('rule_id', 'Unknown')) for s in shadow_list])
    else:
        row["shadow_blocked"] = ""

    # 5. Memory Audit (E1) - Memory retrieval details
    mem_audit = t.get("memory_audit", {})
    if mem_audit:
        row["mem_retrieved_count"] = mem_audit.get("retrieved_count", 0)
        row["mem_cognitive_system"] = mem_audit.get("cognitive_system", "")
        row["mem_surprise"] = mem_audit.get("surprise_value", 0.0)
        row["mem_retrieval_mode"] = mem_audit.get("retrieval_mode", "")
        memories = mem_audit.get("memories", [])
        if memories:
            emotions = [m.get("emotion", "neutral") for m in memories if isinstance(m, dict)]
            sources = [m.get("source", "personal") for m in memories if isinstance(m, dict)]
            # Ties go to the value retrieved first. `max(set(...))` broke ties by
            # set iteration order, which follows per-process string hashing, so
            # two identical runs could disagree on a tied row.
            row["mem_top_emotion"] = max(dict.fromkeys(emotions), key=emotions.count) if emotions else ""
            row["mem_top_source"] = max(dict.fromkeys(sources), key=sources.count) if sources else ""
        else:
            row["mem_top_emotion"] = ""
            row["mem_top_source"] = ""
    else:
        row["mem_retrieved_count"] = 0
        row["mem_cognitive_system"] = ""
        row["mem_surprise"] = 0.0
        row["mem_retrieval_mode"] = ""
        row["mem_top_emotion"] = ""
        row["mem_top_source"] = ""

    # 6. Social Audit (E2) - Social context details.
    # `visible_actions` is a dict whose keys come
    # from the domain's social context provider — each domain supplies
    # whatever ``<skill>_neighbors`` count it wants to surface. Iterate
    # the dict instead of hardcoding skill names so the audit writer
    # stays domain-neutral. Downstream column names are still
    # ``social_<key>``; existing per-domain CSVs reproduce byte-identical
    # because each domain still emits the same dict keys it did before.
    # Broker-owned column names (must NOT be reused as visible_actions
    # dict keys by domains): ``gossip_count`` / ``neighbor_count`` /
    # ``network_density``. The loop runs AFTER the broker-owned writes
    # so a domain that accidentally collides on these key names cannot
    # silently overwrite them.
    social_audit = t.get("social_audit", {})
    if social_audit:
        row["social_gossip_count"] = len(social_audit.get("gossip_received", []))
        row["social_neighbor_count"] = social_audit.get("neighbor_count", 0)
        row["social_network_density"] = social_audit.get("network_density", 0.0)
        visible = social_audit.get("visible_actions", {})
        for vkey, vval in visible.items():
            row[f"social_{vkey}"] = vval
    else:
        row["social_gossip_count"] = 0
        row["social_neighbor_count"] = 0
        row["social_network_density"] = 0.0

    # 7. Cognitive Audit (E3) - Cognitive state details
    cog_audit = t.get("cognitive_audit", {})
    if cog_audit:
        row["cog_system_mode"] = cog_audit.get("system_mode", "")
        row["cog_surprise_value"] = cog_audit.get("surprise", 0.0)
        row["cog_is_novel_state"] = cog_audit.get("is_novel_state", False)
        row["cog_margin_to_switch"] = cog_audit.get("margin_to_switch", 0.0)
    else:
        row["cog_system_mode"] = ""
        row["cog_surprise_value"] = 0.0
        row["cog_is_novel_state"] = False
        row["cog_margin_to_switch"] = 0.0

    # 8. Rule Breakdown (B.5) - Rules hit by category
    rule_breakdown = t.get("rule_breakdown", {})
    row["rules_personal_hit"] = rule_breakdown.get("personal", 0)
    row["rules_social_hit"] = rule_breakdown.get("social", 0)
    row["rules_thinking_hit"] = rule_breakdown.get("thinking", 0)
    row["rules_physical_hit"] = rule_breakdown.get("physical", 0)
    row["rules_semantic_hit"] = rule_breakdown.get("semantic", 0)

    # 8b. Hallucination type from validation issues
    hall_types = [i.get("hallucination_type") for i in issues if i.get("hallucination_type")]
    row["hallucination_types"] = "|".join(hall_types) if hall_types else ""

    # 9. Construct Tracking — dynamic extraction from reasoning dict.
    reasoning_dict = skill_prop.get("reasoning", {}) if isinstance(skill_prop.get("reasoning"), dict) else {}
    for key, val in reasoning_dict.items():
        if any(key.endswith(suffix) for suffix in _CONSTRUCT_SUFFIXES):
            row[f"construct_{key}"] = val

    # 10. Rule Evaluation Details
    rules_evaluated = t.get("rules_evaluated", [])
    triggered_rules = t.get("triggered_rules", [])
    row["rules_evaluated_count"] = len(rules_evaluated) if rules_evaluated else 0
    row["rules_triggered"] = "|".join(triggered_rules) if triggered_rules else ""

    # Condition match details (first 3 for CSV)
    condition_results = t.get("condition_results", [])
    for i in range(3):
        if i < len(condition_results):
            cond_result = condition_results[i]
            row[f"condition_{i}_rule"] = cond_result.get("rule_id", "")
            row[f"condition_{i}_matched"] = cond_result.get("matched", False)
        else:
            row[f"condition_{i}_rule"] = ""
            row[f"condition_{i}_matched"] = ""

    # 11. World-side commit.
    # KEY-GATED: only traces from a coupled run carry
    # execution_result.action_context.world_delta (set by
    # EnvironmentCouplingAdapter.execute_skill), and CSV fieldnames are
    # derived from row keys — so frozen-domain traces gain NO new columns
    # and frozen CSVs stay byte-identical. With the keys present, world
    # commits reach the compare_audit_csv verification plane (and crash-
    # recovered CSVs, which share this function) instead of JSONL-only.
    exec_result = t.get("execution_result") or {}
    action_ctx = exec_result.get("action_context") or {}
    # Key-gated, generic record of rule exceptions actually used by execution.
    # Domains that emit none retain their original row keys and CSV bytes.
    if "rule_exceptions_used" in action_ctx:
        row["rule_exceptions_used"] = "|".join(action_ctx["rule_exceptions_used"])
    world_delta = action_ctx.get("world_delta")
    if isinstance(world_delta, dict):
        for wkey, wval in (world_delta.get("world_changes") or {}).items():
            row[f"world_{wkey}"] = wval
        row["world_contention_rule"] = world_delta.get(
            "contention_rule", action_ctx.get("contention_rule", "")
        )

    return {k: _sanitize_text(v) for k, v in row.items()}


def compute_csv_fieldnames(rows: List[Dict[str, Any]],
                           audit_priority: Optional[List[str]] = None) -> List[str]:
    """Compute priority-ordered fieldname list given a batch of row dicts.

    Mirrors the column ordering logic in GenericAuditWriter._export_csv so
    crash-recovered CSVs match live-written CSVs column-for-column.
    """
    if not rows:
        return []
    all_keys_set: set = set().union(*(d.keys() for d in rows))
    construct_cols = sorted(
        k for k in all_keys_set
        if k.startswith("construct_") and k != "construct_completeness"
    )

    priority_keys = [
        "step_id", "year", "agent_id",
        "proposed_skill", "final_skill", "status", "fallback_activated",
        "retry_count", "format_retries", "validated", "failed_rules", "shadow_blocked",
        "parse_layer", "parse_confidence", "construct_completeness",
        *construct_cols,
        "rules_evaluated_count", "rules_triggered",
        "mem_retrieved_count", "mem_cognitive_system", "mem_surprise",
        "social_gossip_count", "social_neighbor_count",
        "cog_system_mode", "cog_surprise_value", "cog_is_novel_state",
        "rules_personal_hit", "rules_social_hit", "rules_thinking_hit",
        "rules_physical_hit", "rules_semantic_hit", "hallucination_types",
    ]
    if audit_priority and isinstance(audit_priority, list):
        priority_keys = ["step_id", "agent_id"] + audit_priority + [
            k for k in priority_keys
            if k not in ["step_id", "agent_id"] + audit_priority
        ]
    return priority_keys + [k for k in sorted(list(all_keys_set)) if k not in priority_keys]


class GenericAuditWriter:
    """
    Generic audit writer for any agent type.
    
    Uses Dict-based traces instead of typed dataclasses.
    Automatically creates per-agent-type files.
    """
    
    def __init__(self, config: AuditConfig):
        self.config = config
        self.output_dir = Path(config.output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        if config.clear_existing_traces:
            raw_dir = self.output_dir / "raw"
            if raw_dir.exists():
                # Refuse to clear the traces of a COMPLETED run. A manifest is written only
                # by _finalize_experiment, so its presence means this directory already
                # holds a finished experiment.
                #
                # Without this guard the sequence is: an operator mistypes one field of a
                # launch command, points --output at a finished seed, and this loop unlinks
                # that seed's raw/*_traces.jsonl seconds later. During a run the JSONL is
                # the ONLY durable artifact -- the audit CSV, the manifest and the summaries
                # are all written at finalize -- so ten hours of work is destroyed before
                # anything has been produced to replace it. The runner does not refuse an
                # existing --output, and e3_run_integrity.py never compares the manifest's
                # seed to the directory name, so the result would also be certified under
                # the wrong seed.
                #
                # Raising is the safe failure direction here: a false refusal costs an
                # operator one rename, and the guard is trivially bypassed by pointing at a
                # fresh directory, which is what was wanted anyway. Added after
                # the hazard was found while seed 42 of a five-seed queue was still running.
                if (self.output_dir / "reproducibility_manifest.json").exists():
                    raise RuntimeError(
                        f"{self.output_dir} already holds a completed run "
                        f"(reproducibility_manifest.json is present). Refusing to clear its "
                        f"raw/*_traces.jsonl. Point --output at a new directory, or move the "
                        f"existing one aside first."
                    )
                for trace_file in raw_dir.glob("*_traces.jsonl"):
                    try:
                        trace_file.unlink()
                    except OSError as e:
                        logger.warning(f"[Audit] Could not clear trace file {trace_file}: {e}")
        
        # Track file handles per agent type
        self._files: Dict[str, Path] = {}
        self._run_metadata = audit_run_metadata()
        # P1d-2: set by _export_csv when the CORRECTED column set is written,
        # so finalize() can restamp the summary's audit_schema_version from the
        # same fieldname detection the sidecar uses. Starts False; a flag-OFF
        # run never flips it, so audit_summary.json keeps "2" byte-for-byte.
        self._corrected_columns_detected = False
        
        # Summary stats per agent type
        self.summary = {
            "experiment_name": config.experiment_name,
            **self._run_metadata,
            "agent_types": {},
            "total_traces": 0,
            "validation_errors": 0,
            "validation_warnings": 0,
            "structural_faults_fixed": 0,  # Format issues fixed by retry
            "total_format_retries": 0,     # Total format retry attempts
            "validator_health": {},
            # count of JSONL events lost to terminal flush failure
            # (max retries exhausted). Pre-fix the buffer was NOT
            # cleared on final failure, causing the events to be
            # re-appended on the next flush → duplicate JSONL lines
            # that inflate IBR + decision counts. Fix: discard buffer
            # on final failure (data loss is detectable;
            # data duplication is not) + emit this counter so
            # downstream consumers can detect partial runs.
            "jsonl_events_lost": 0,
        }
        
        # Buffer for CSV export
        self._trace_buffer: Dict[str, List[Dict[str, Any]]] = {}
        
        # Buffer for JSONL writes (Performance Optimization)
        self._jsonl_buffer: Dict[str, List[str]] = {}
        self._jsonl_buffer_size = 1  # Flush every trace for real-time observability
        # Thread safety for workers > 1 using a re-entrant RLock: the
        # whole write_trace body now runs under it (summary/validator_health
        # counters were mutated OUTSIDE the lock — non-atomic += on shared
        # dicts lost updates under concurrent workers), and the body's inner
        # JSONL-buffer acquisition re-enters the same lock.
        self._write_lock = threading.RLock()

        # Track which aggregate dict keys have been observed across all traces
        # so we can emit a one-time WARNING at first-trace time if any are
        # absent (they would otherwise silently degrade to hardcoded defaults
        # — see INVARIANTS.md Invariant 2).
        self._expected_aggregates: Dict[str, str] = {
            "memory_audit":    "mem_* columns (retrieved_count, top_emotion, etc.)",
            "social_audit":    "social_* columns (gossip, neighbor_count, etc.)",
            "cognitive_audit": "cog_* columns (surprise, novel_state, etc.)",
            "rule_breakdown":  "rules_* columns (personal_hit, social_hit, etc.)",
        }
        self._startup_warned: bool = False
        # Agent types with psychological_framework: none.
        # They have no appraisal, so their cog_* columns are placeholders by
        # design and a missing cognitive_audit is not worth a warning. Set by
        # ExperimentBuilder.
        self.no_appraisal_agent_types: set = set()
        # O1: (agent_type, utilization-decile) pairs already warned about —
        # keeps the live context-budget tripwire to a handful of log lines.
        self._ctx_budget_warned: set = set()

    def _get_file_path(self, agent_type: str) -> Path:
        """Get or create file path for agent type (JSONL traces in raw/ subdir)."""
        if agent_type not in self._files:
            raw_dir = self.output_dir / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            self._files[agent_type] = raw_dir / f"{agent_type}_traces.jsonl"
        return self._files[agent_type]
    
    def write_trace(
        self,
        agent_type: str,
        trace: Dict[str, Any],
        validation_results: Optional[List] = None
    ) -> None:
        """Write a generic trace for any agent type (thread-safe).

        F6 (2026-06-10): the whole body runs under ``_write_lock`` (an RLock —
        the inner JSONL-buffer block re-enters it). Pre-fix only the buffer
        was locked while the summary / validator_health counters mutated
        outside it, allowing lost-update undercounts in audit_summary.json
        under ``workers > 1``.
        """
        with self._write_lock:
            self._write_trace_locked(agent_type, trace, validation_results)

    def _write_trace_locked(
        self,
        agent_type: str,
        trace: Dict[str, Any],
        validation_results: Optional[List] = None
    ) -> None:
        """Body of :meth:`write_trace`; caller holds ``_write_lock``."""
        # Framework invariant check — on first trace, warn once if any
        # expected aggregate dict key is absent (would cause silent
        # degradation to hardcoded column defaults). See INVARIANTS.md §2.
        if not self._startup_warned:
            absent = [
                f"'{key}' (would populate: {cols})"
                for key, cols in self._expected_aggregates.items()
                if key not in trace
                and not (key == "cognitive_audit"
                         and agent_type in self.no_appraisal_agent_types)
            ]
            if absent:
                logger.warning(
                    f"[AuditInvariant] First trace for '{agent_type}' is "
                    f"missing upstream aggregate dict(s): {absent}. CSV "
                    f"columns derived from these keys will carry hardcoded "
                    f"default placeholders. See broker/INVARIANTS.md §2 "
                    f"and _RESERVED_DICT_KEYS in framework invariant tests."
                )
            self._startup_warned = True

        # Ensure required fields
        trace.setdefault("timestamp", datetime.now().isoformat())
        trace.setdefault("agent_type", agent_type)

        # LIVE context-budget tripwire.
        # context_utilization has been recorded per row since R5-C, but
        # nothing watched it during the run — when prompt_tokens approaches
        # num_ctx, ollama silently truncates the prompt HEAD (system/role
        # text dies first), the purest silent failure. Warn once per
        # (agent_type, decile-above-90%) so a 42-yr batch logs a handful of
        # lines, not thousands. Log-only: no trace/CSV key is touched.
        llm_stats = trace.get("llm_stats")
        if not isinstance(llm_stats, dict):
            llm_stats = {}
        try:
            # Read the WIDEST attempt of the decision, not the last one. Since
            # `prompt_tokens` is the last attempt's (so it and
            # `num_ctx` describe one call and `context_utilization` is their
            # true ratio); the advisory pass runs before the governance retry
            # loop and can be the widest call, so a decision that truncated
            # mid-way would otherwise go unwarned. `*_peak` is JSONL-only and
            # absent from legacy traces, which then fall back to the pair that
            # is present.
            _pt = float(llm_stats.get("prompt_tokens_peak")
                        or llm_stats.get("prompt_tokens") or 0)
            _nc = float(llm_stats.get("num_ctx_peak")
                        or llm_stats.get("num_ctx") or 0)
            if _nc > 0 and _pt / _nc > 0.9:
                # cap at 10 so every >=100% case shares one bucket
                _bucket = (agent_type, min(int((_pt / _nc) * 10), 10))
                if _bucket not in self._ctx_budget_warned:
                    self._ctx_budget_warned.add(_bucket)
                    logger.warning(
                        f"[Audit:ContextBudget] {agent_type} prompt is at "
                        f"{_pt / _nc:.0%} of num_ctx ({int(_pt)}/{int(_nc)}). "
                        f"Above ~100% the LLM server silently drops the "
                        f"prompt HEAD (instructions die first). Raise "
                        f"global_config.llm.num_ctx or trim memory/social "
                        f"content. (Warned once per agent_type per decile.)"
                    )
        except (TypeError, ValueError):
            pass  # malformed stats never block the audit plane
        
        # Add basic validation info if provided
        if validation_results:
            # Respect existing 'validated' flag if already set by broker (e.g. final attempt status)
            if "validated" not in trace:
                trace["validated"] = all(r.valid for r in validation_results)
            
            trace["validation_issues"] = []
            seen_issues = set()

            trace["shadow_blocked"] = []
            seen_shadow = set()

            trace["validation_warnings_list"] = []
            seen_warnings = set()

            for r in validation_results:
                metadata = getattr(r, "metadata", None) or {}
                if metadata.get("exception_used") is True:
                    continue
                rid = metadata.get("rule_id")
                if (
                    not rid
                    and r.valid
                    and not getattr(r, "warnings", None)
                    and not metadata.get("shadow_blocked")
                ):
                    continue
                rid = rid or "Unknown"
                vh = self.summary["validator_health"].setdefault(rid, {
                    "rule_id": rid, "seen_count": 0, "fire_count": 0,
                    "warn_count": 0, "error_path_count": 0,
                })
                vh["seen_count"] += 1
                if not r.valid:
                    vh["fire_count"] += 1
                elif getattr(r, "warnings", None):
                    vh["warn_count"] += 1
                if metadata.get("error_path"):
                    vh["error_path_count"] += 1
                _at = agent_type if agent_type else trace.get("agent_type", "Unknown")
                _vbt = self.__dict__.setdefault("_validator_health_by_type", {})
                vht = _vbt.setdefault(_at, {}).setdefault(rid, {
                    "agent_type": _at, "rule_id": rid, "seen_count": 0,
                    "fire_count": 0, "warn_count": 0, "error_path_count": 0,
                })
                vht["seen_count"] += 1
                if not r.valid:
                    vht["fire_count"] += 1
                elif getattr(r, "warnings", None):
                    vht["warn_count"] += 1
                if metadata.get("error_path"):
                    vht["error_path_count"] += 1

                if metadata.get("shadow_blocked"):
                    for rid in metadata["shadow_blocked"]:
                        if rid not in seen_shadow:
                            trace["shadow_blocked"].append({
                                "rule_id": rid,
                                "validator": getattr(r, 'validator_name', 'Unknown'),
                                "would_block_level": metadata.get("would_block_level", "ERROR"),
                            })
                            seen_shadow.add(rid)

                if not r.valid:
                    self.summary["validation_errors"] += 1
                    issue_key = (rid, tuple(r.errors))
                    if issue_key not in seen_issues:
                        issue = {
                            "validator": getattr(r, 'validator_name', 'Unknown'),
                            "rule_id": rid,
                            "errors": r.errors
                        }
                        if metadata.get("hallucination_type"):
                            issue["hallucination_type"] = metadata["hallucination_type"]
                        # carry the terminal-taxonomy subset of
                        # ValidationResult.metadata into the issue entry — without it
                        # the entire machinery (classify_terminal rules
                        # 6-7 read issue["metadata"]["expected_terminal"] /
                        # ["feasible_actions"]) could never fire on real audit data.
                        # JSONL-additive only; the CSV plane (failed_rules) reads just
                        # the rid, so frozen CSVs are untouched.
                        taxonomy_meta = {
                            k: metadata[k]
                            for k in ("expected_terminal", "constraint_type", "feasible_actions")
                            if k in metadata
                        }
                        if taxonomy_meta:
                            issue["metadata"] = taxonomy_meta
                        trace["validation_issues"].append(issue)
                        seen_issues.add(issue_key)
                elif r.valid and hasattr(r, 'warnings') and r.warnings:
                    self.summary["validation_warnings"] += 1
                    warn_key = (rid, tuple(r.warnings))
                    if warn_key not in seen_warnings:
                        trace["validation_warnings_list"].append({
                            "validator": getattr(r, 'validator_name', 'Unknown'),
                            "rule_id": rid,
                            "warnings": r.warnings
                        })
                        seen_warnings.add(warn_key)
        else:
            trace["validated"] = True
            trace["validation_issues"] = []
            trace["shadow_blocked"] = []
            trace["validation_warnings_list"] = []

        
        # Update summary
        self.summary["total_traces"] += 1
        if agent_type not in self.summary["agent_types"]:
            self.summary["agent_types"][agent_type] = {
                "total": 0,
                "decisions": {}
            }
        self.summary["agent_types"][agent_type]["total"] += 1
        
        # Track decision
        decision = trace.get("decision", trace.get("approved_skill", {}).get("skill_name", "unknown"))
        decisions = self.summary["agent_types"][agent_type]["decisions"]
        decisions[decision] = decisions.get(decision, 0) + 1

        # Track structural faults (format retries)
        format_retries = trace.get("format_retries", 0)
        if format_retries > 0:
            self.summary["total_format_retries"] += format_retries
            self.summary["structural_faults_fixed"] += 1  # Count traces with faults fixed

        # Buffered JSONL write (Optimized: flush every N traces)
        # The old top-level raw_output truncation was
        # REMOVED — it was self-defeating (skill_proposal.raw_output inside
        # the same line was never truncated, so the full string persisted
        # anyway and the "size saving" was illusory) and it made
        # recover_csv_from_jsonl's output silently diverge from the live CSV.
        # JSONL is the declared source of truth; the CSV is a projection.
        file_path = self._get_file_path(agent_type)
        json_line = json.dumps(trace, ensure_ascii=False, default=str) + '\n'
        
        with self._write_lock:
            if agent_type not in self._jsonl_buffer:
                self._jsonl_buffer[agent_type] = []
                # P1d-2: this record is written when the FIRST trace for the
                # agent type arrives, and the CSV column set is not known until
                # every trace is in (`compute_csv_fieldnames` unions keys across
                # all rows). So its `audit_schema_version` is deliberately left
                # at the base constant — it cannot be resolved here without
                # guessing from one row. The sidecar, `audit_summary.json` and
                # `run_integrity.json` are the authoritative stamps for the
                # corrected set; docs/AUDIT_SCHEMA.md states this so nobody
                # reads a "2" here as a claim about the CSV.
                metadata_record = {
                    "_metadata": dict(self._run_metadata),
                    "agent_type": agent_type,
                }
                metadata_line = json.dumps(
                    metadata_record, ensure_ascii=False, default=str
                ) + '\n'
                self._jsonl_buffer[agent_type].append(metadata_line)
            self._jsonl_buffer[agent_type].append(json_line)

            # Flush buffer when threshold reached
            if len(self._jsonl_buffer[agent_type]) >= self._jsonl_buffer_size:
                self._flush_jsonl_buffer(agent_type, file_path)

            # Buffer for CSV
            if agent_type not in self._trace_buffer:
                self._trace_buffer[agent_type] = []
            self._trace_buffer[agent_type].append(trace)
    
    def finalize(self) -> Dict[str, Any]:
        """Write validator health, export CSVs, scan sentinels, THEN write the
        summary (F11, 2026-06-10: audit_summary.json is written LAST so it can
        carry the sentinel warnings + CSV-export failures — previously those
        were log-only and a pipeline-leak run left zero machine-readable
        evidence in the artifacts, the 2026-04-19 class)."""
        self.summary["finalized_at"] = datetime.now().isoformat()

        # Flush remaining JSONL buffers before closing
        with self._write_lock:
            for agent_type in list(self._jsonl_buffer.keys()):
                file_path = self._get_file_path(agent_type)
                self._flush_jsonl_buffer(agent_type, file_path)

        summary_path = self.output_dir / "audit_summary.json"

        vh = self.summary.get("validator_health", {})
        if vh or getattr(self.config, "always_write_validator_health", False):
            import csv as _csv
            vh_path = self.output_dir / "validator_health.csv"
            cols = ["rule_id", "seen_count", "fire_count", "warn_count",
                    "error_path_count", "fire_rate"]
            with open(vh_path, "w", newline="", encoding="utf-8-sig") as f:
                w = _csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
                w.writeheader()
                for rid in sorted(vh):
                    row = dict(vh[rid])
                    seen = row.get("seen_count", 0) or 0
                    row["fire_rate"] = round(row.get("fire_count", 0) / seen, 4) if seen else 0.0
                    w.writerow(row)
            logger.info(f"[Audit] Validator health: {vh_path}")
        vht_all = getattr(self, "_validator_health_by_type", {})
        if vht_all:
            import csv as _csv2
            _recs = [rec for _inner in vht_all.values() for rec in _inner.values()]
            _rule_fire = {}
            for _rec in _recs:
                _agg = _rule_fire.setdefault(_rec["rule_id"], {"seen": 0, "fire": 0})
                _agg["seen"] += _rec.get("seen_count", 0)
                _agg["fire"] += _rec.get("fire_count", 0)
            vht_path = self.output_dir / "validator_health_by_agent_type.csv"
            cols2 = ["agent_type", "rule_id", "seen_count", "fire_count",
                     "warn_count", "error_path_count", "fire_rate", "dead_for_all"]
            with open(vht_path, "w", newline="", encoding="utf-8-sig") as f:
                w2 = _csv2.DictWriter(f, fieldnames=cols2, extrasaction="ignore")
                w2.writeheader()
                for rec in sorted(_recs, key=lambda r: (str(r.get("agent_type")), str(r.get("rule_id")))):
                    rec = dict(rec)
                    seen = rec.get("seen_count", 0) or 0
                    rec["fire_rate"] = round(rec.get("fire_count", 0) / seen, 4) if seen else 0.0
                    g = _rule_fire.get(rec["rule_id"], {"seen": 0, "fire": 0})
                    rec["dead_for_all"] = bool(g["seen"] > 0 and g["fire"] == 0)
                    w2.writerow(rec)
            logger.info(f"[Audit] Validator health (per-agent-type): {vht_path}")
            for _rid, g in sorted(_rule_fire.items()):
                if g["seen"] > 0 and g["fire"] == 0:
                    logger.warning(
                        f"[Audit] DEAD VALIDATOR: rule '{_rid}' never fired "
                        f"across {g['seen']} decisions (possible inert/misconfigured rule)"
                    )
                elif g["fire"] > 0:
                    _inactive = sorted(
                        str(r.get("agent_type")) for r in _recs
                        if r.get("rule_id") == _rid and r.get("seen_count", 0) > 0
                        and r.get("fire_count", 0) == 0
                    )
                    if _inactive:
                        logger.info(
                            f"[Audit] rule '{_rid}' inactive for agent-type(s) "
                            f"{_inactive} (active elsewhere - likely scope-expected)"
                        )
        
        # Export CSVs (export failures are recorded into the summary by
        # _export_csv's except handler — F11)
        for agent_type, traces in self._trace_buffer.items():
            self._export_csv(agent_type, traces)

        # Framework invariant check — see broker/INVARIANTS.md Invariant 2.
        # Warn (not raise) if any semantic signal column is silently constant,
        # which is that silent-dropout failure pattern. The warnings
        # ALSO land in the summary so the artifact carries the evidence.
        sentinel_warnings: Dict[str, List[str]] = {}
        for agent_type, traces in self._trace_buffer.items():
            warnings_found = detect_audit_sentinels(
                _sentinel_scan_rows(traces))
            for warning in warnings_found:
                logger.warning(f"[Audit:{agent_type}] {warning}")
            if warnings_found:
                sentinel_warnings[agent_type] = list(warnings_found)
        if sentinel_warnings:
            self.summary["audit_sentinel_warnings"] = sentinel_warnings

        # P1d-2: restamp the schema version from what was actually WRITTEN.
        # `audit_run_metadata()` runs at construction time, before any column
        # set exists, so it can only stamp the base constant "2" — and on a
        # corrected run that told an analyst reading audit_summary.json to
        # apply the wrong contract, while the sidecar next to it said "3".
        # Same fieldname detection as the sidecar, so the two cannot disagree.
        # Flag-OFF never reaches this branch, so the summary keeps "2" exactly.
        if self._corrected_columns_detected:
            self.summary["audit_schema_version"] = AUDIT_SCHEMA_VERSION_CORRECTED

        # Export summary JSON — LAST, so it captures everything above (F11).
        with open(summary_path, 'w', encoding='utf-8') as f:
            json.dump(self.summary, f, indent=2, ensure_ascii=False)

        logger.info(f"[Audit] Finalized. Summary: {summary_path}")
        return self.summary
    
    def _flush_jsonl_buffer(self, agent_type: str, file_path: Path) -> None:
        """Flush buffered JSONL lines to disk + fsync.

        Phase 6G crash-resistance fix (2026-05-15): explicit os.fsync after
        each flush so a process crash mid-year cannot lose recent traces in
        the OS page cache. Per-call cost is ~1 ms on SSDs, negligible
        against LLM inference time. Combined with the JSONL-to-CSV recovery
        CLI (`broker.tools.recover_csv_from_jsonl`), this closes the
        2026-05-13/14 14-hour-data-loss failure mode.
        """
        if agent_type not in self._jsonl_buffer or not self._jsonl_buffer[agent_type]:
            return

        import time
        max_retries = 3
        for attempt in range(max_retries):
            try:
                with open(file_path, 'a', encoding='utf-8') as f:
                    f.writelines(self._jsonl_buffer[agent_type])
                    f.flush()
                    os.fsync(f.fileno())
                self._jsonl_buffer[agent_type] = [] # Clear buffer
                break
            except (OSError, IOError) as e:
                if attempt == max_retries - 1:
                    # Previously, this error path logged without clearing the
                    # buffer. The next flush re-appended the same
                    # lines, producing duplicate JSONL rows that
                    # inflate per-agent decision counts (IBR climbs
                    # spuriously) + corrupt
                    # broker.tools.recover_csv_from_jsonl output.
                    # Trade-off: discarding buffer = data loss
                    # (detectable via the lost-event counter below);
                    # keeping = data duplication (undetectable, looks
                    # like real activity). Pick loss — same v0.88.15
                    # lesson family as F1 / F3 in this patch:
                    # detectable data loss > undetectable corruption.
                    lost = len(self._jsonl_buffer[agent_type])
                    logger.error(
                        f" [AuditWriter:Error] Final failure flushing "
                        f"{lost} events to {file_path}: {e}. Discarding "
                        f"buffer to prevent next-flush duplication. "
                        f"Run summary will record jsonl_events_lost += "
                        f"{lost} for downstream detection.",
                        exc_info=True,
                    )
                    self._jsonl_buffer[agent_type] = []
                    self.summary["jsonl_events_lost"] = (
                        self.summary.get("jsonl_events_lost", 0) + lost
                    )
                else:
                    time.sleep(1.0)

    @staticmethod
    def sanitize_text(val: Any) -> Any:
        """Sanitize text for CSV compatibility (remove newlines and problematic characters)."""
        if not isinstance(val, str):
            return val
        # Replace newlines with spaces and escaped commas/quotes if needed
        # Standard CSV writers handle commas/quotes with quoting, but newlines often break row parsing in simple viewers
        return val.replace('\n', ' ').replace('\r', ' ').strip()

    def _export_csv(self, agent_type: str, traces: List[Dict[str, Any]]):
        """Export buffered traces to flat CSV with deep governance fields.

        F5 fix (post-Phase-6T silent-failure audit, 2026-05-27):
        wrap the CSV write in try/except OSError so a disk-full /
        read-only path raised here does NOT propagate out of
        :meth:`finalize`, skipping subsequent per-agent-type
        exports + the summary write. Pre-fix the user only saw the
        raw OSError — no signal that "the run completed, only the
        CSV export for this agent_type failed". The error is
        logged with the agent_type + path so operators can debug.

        feat/v3-parallel-determinism: ``traces`` lands in
        ``self._trace_buffer[agent_type]`` in WRITE-LOCK ACQUISITION order
        (``write_trace``), which is thread-COMPLETION order under
        ``workers > 1``, not the order agents were submitted in. Sorted
        here by ``step_id`` (stable, so tied rows keep their buffer order)
        so the exported CSV's row order is the same regardless of worker
        count or thread scheduling; a no-op at ``workers == 1``, where
        append order already equals step_id order. The key is crash-proof:
        a row whose ``step_id`` is missing, ``None``, or not an ``int`` (a
        legacy or malformed trace) sorts after every numbered row instead
        of raising -- ``int`` is checked explicitly rather than trusting a
        bare comparison, because Python raises ``TypeError`` comparing an
        ``int`` to a ``str`` or ``None``, which a less careful key would
        let crash ``finalize()`` on exactly the malformed row this guard
        exists for.
        """
        self.output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = self.output_dir / f"{agent_type}_governance_audit.csv"
        schema_path = self.output_dir / f"{agent_type}_governance_audit.schema.json"
        if not traces: return

        traces = sorted(
            traces,
            key=lambda t: (
                (0, t["step_id"]) if isinstance(t.get("step_id"), int)
                else (1, 0)
            ),
        )
        flat_rows = [trace_to_csv_row(t) for t in traces]

        if not flat_rows: return

        # Single source of truth for column ordering — shared with
        # broker.tools.recover_csv_from_jsonl so crash-recovered CSVs are
        # column-identical to live-finalized CSVs.
        audit_priority = None
        if traces and "_audit_priority" in traces[0]:
            cand = traces[0]["_audit_priority"]
            if isinstance(cand, list):
                audit_priority = cand
        fieldnames = compute_csv_fieldnames(flat_rows, audit_priority=audit_priority)

        try:
            with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore', quoting=csv.QUOTE_ALL)
                writer.writeheader()
                writer.writerows(flat_rows)
            # Sidecar schema stamp — a NEW artifact (frozen
            # result dirs on disk are untouched) recording which schema
            # version + column set produced this CSV. Closes the "CSV carries
            # no version; two analysts read the same file differently" gap
            # (the v21 duplicate-column incident class).
            # The corrected-columns flag state, detected from the column
            # set itself rather than plumbed down from the config — the writer
            # holds no config object, and self-description cannot drift from
            # what the CSV actually contains.
            corrected = "execution_path" in fieldnames
            if corrected:
                # P1d-2: remembered so finalize() can restamp the SUMMARY with
                # the same answer. Set before the write, so a sidecar write that
                # fails on I/O still leaves the summary honest about the columns
                # the CSV actually carries.
                self._corrected_columns_detected = True
            sidecar = {
                # P1d: the corrected set is schema "3", not "2". Under the flag
                # `fallback_activated` keeps its name and answers a different
                # question and aborted steps gain rows, so an analyst reading
                # "2" here would apply the wrong contract to the file in hand.
                # Flag-OFF still writes "2", which is what the golden test pins.
                "audit_schema_version": (
                    AUDIT_SCHEMA_VERSION_CORRECTED if corrected
                    else AUDIT_SCHEMA_VERSION
                ),
                "git_commit_short": self._run_metadata.get("git_commit_short", "unavailable"),
                "row_count": len(flat_rows),
                "fieldnames": fieldnames,
            }
            # Emitted ONLY when the flag was ON: adding a key unconditionally
            # would change every flag-OFF sidecar, and the sidecar is an audit
            # artifact that published corpora must reproduce byte-for-byte.
            # Absence of the key therefore means the flag was OFF (or the run
            # predates it).
            if corrected:
                sidecar["corrected_status_columns"] = True
            with open(schema_path, 'w', encoding='utf-8') as f:
                json.dump(sidecar, f, indent=2, ensure_ascii=False)
        except OSError as e:
            logger.error(
                f"[AuditWriter:Error] CSV export for agent_type=%r "
                f"to %s failed: %s. The raw JSONL traces at "
                f"raw/{agent_type}_traces.jsonl are still on disk; "
                f"downstream consumers can reconstruct the CSV via "
                f"broker.tools.recover_csv_from_jsonl. Continuing "
                f"finalize so other agent_types + the summary save "
                f"still run.",
                agent_type, csv_path, e,
                exc_info=True,
            )
            # F11: the failure must also reach the artifact plane — finalize
            # writes the summary LAST, so this lands in audit_summary.json.
            # Review batch-2 W1: distinguish a sidecar-only failure (CSV is
            # intact on disk — do NOT recover) from a CSV-write failure.
            csv_intact = csv_path.exists()
            self.summary.setdefault("csv_export_failures", []).append({
                "agent_type": agent_type,
                "path": str(schema_path if csv_intact else csv_path),
                "csv_intact": csv_intact,
                "error": repr(e),
            })


# Aliases
AuditWriter = GenericAuditWriter
