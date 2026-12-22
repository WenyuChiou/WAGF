# WAGF metrics catalogue

The complete list of metrics this skill can include in an experiment
matrix. Adding a new metric requires implementing the formula in
`examples/<domain>/analysis/` first. Do NOT include any metric not
listed here.

## ibr (Irrational Behaviour Rate)

- **Domains**: flood, irrigation
- **Definition**: the share of decisions whose action breaks a behavioural rule
  given the agent's own stated appraisal. The rules and the exact denominator
  are in the module docstrings; read them before you quote a value.
  - flood: rules R1 (inaction at high threat), R3 (relocation at low threat),
    R4 (elevation at low threat). R5 (re-elevation) is tracked but not counted.
  - irrigation: rules TR1 (increase at high scarcity) and TR3 (decrease at low
    scarcity).
- **Canonical scripts**:
  - flood: `examples/single_agent/analysis/paper_measures.py`
    (`behavioural_ibr_pct`) and `examples/single_agent/analysis/flood_ibr_v2.py`
  - irrigation: `examples/irrigation_abm/analysis/paper_measures.py`
    (`behavioural_ibr_pct`) and `examples/irrigation_abm/analysis/v3_metrics.py`
    (`ibr_metrics`)
  - each `paper_measures.py` also has a wider all-rules column; it is not the IBR.
- **Before quoting any value**, read
  `.claude/skills/llm-agent-audit-trace-analyzer/references/metrics_definitions.md`
  and state the denominator and the action column used.
- **Output**: a percentage per run.
- **Use for**: governance-effect comparison (governed against no-validator).

## ehe (Effective Heterogeneity Entropy)

- **Domains**: flood (k=4), irrigation (k=3)
- **Definition**: normalized Shannon entropy of the executed-action distribution,
  divided by `log2(k)`.
- **Canonical script**: `action_entropy` in
  `examples/single_agent/analysis/paper_measures.py` (flood) and
  `examples/irrigation_abm/analysis/paper_measures.py` (irrigation).
- **Output**: float in [0, 1].
- **Important**: compute one EHE per seed from all decisions of that run; do
  NOT yearly-average then mean.
- **Use for**: behavioural diversity.

## rejection_rate

- **Domains**: flood, irrigation, MA flood
- **Definition**: fraction of decisions where `status != "APPROVED"`.
- **Read from**: `household_governance_audit.csv:status`.
- **Output**: fraction in [0, 1].
- **Use for**: governance assertiveness.

## retry_rate

- **Domains**: flood, irrigation, MA flood
- **Definition**: fraction of decisions where `retry_count > 0`.
- **Read from**: `household_governance_audit.csv:retry_count`.
- **Output**: fraction in [0, 1].
- **Use for**: validator-LLM friction.

## mean_retries_per_decision

- **Definition**: mean of `retry_count` across all decisions.
- **Read from**: `household_governance_audit.csv:retry_count`.

## demand_ratio (irrigation only)

- **Definition**: per-agent-row mean of `request / water_right`,
  averaged across agent-year rows.
- **Read from**: `simulation_log.csv:request, water_right`.
- **Output**: float in [0, 1].
- **Use for**: system outcome.

## mean_mead_level (irrigation only)

- **Definition**: per-year mean of `lake_mead_level` averaged across
  the 42-year horizon.
- **Read from**: `simulation_log.csv:lake_mead_level`.
- **Use for**: system outcome.

## min_mead_level (irrigation only)

- **Definition**: minimum `lake_mead_level` across all years.
- **Read from**: `simulation_log.csv:lake_mead_level`.
- **Use for**: system outcome.

## shortage_years (irrigation only)

- **Definition**: count of years with `shortage_tier > 0`.
- **Read from**: `simulation_log.csv:shortage_tier`.
- **Use for**: system outcome.

## median_range_across_seeds (IBR, EHE)

- **Definition**: for each (model, condition), the median and the range
  (min-max) of the per-seed value. The governed-minus-disabled difference is a
  difference of medians; no significance test unless the user asks.
- **Canonical helper**: the per-run output of the case's `paper_measures.py`
  (`projection`); take the median and range over its rows.
- **Output**: (median, min, max, n_seeds).

## NOT in catalogue (refuse)

If user asks for any of these, the skill must refuse and require
either implementing a new script or picking an existing metric:

- "WAGF Coherence Index" — does not exist.
- "Hallucination Severity" — not formalized.
- "Trust score" — not formalized.
- "Composite governance score" — not formalized.
- Any metric whose canonical implementation is not in
  `examples/<domain>/analysis/`.
