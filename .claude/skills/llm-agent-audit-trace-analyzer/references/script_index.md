# Script index — production analyses to call (do NOT reimplement)

When a user request maps to one of these, shell out to the script
directly rather than reimplementing the formula.

## IBR and EHE (flood)

```bash
python -m examples.single_agent.analysis.paper_measures projection --runs DIR [DIR ...] --out CSV
```

Writes one row per run with `behavioural_ibr_pct`, `ehe` and the action shares.
Also importable: `ibr_summary`, `action_entropy`.
`examples/single_agent/analysis/flood_ibr_v2.py` holds the shared IBR family
(`compute_flood_ibr_v2`, `aggregate_over_seeds`).

## IBR and EHE (irrigation)

```bash
python -m examples.irrigation_abm.analysis.paper_measures projection --runs DIR [DIR ...] --out CSV
```

Same output columns for the irrigation case. The underlying IBR is
`examples/irrigation_abm/analysis/v3_metrics.py::ibr_metrics`.

## Audit-CSV sentinel sweep

```python
from broker.components.analytics.audit import detect_audit_sentinels_in_csv
warnings = detect_audit_sentinels_in_csv(
    "examples/.../household_governance_audit.csv"
)
for w in warnings:
    print(w)
```

## Reproducibility manifest collector

```python
from broker.core.experiment_runner import _collect_reproducibility_metadata
manifest = _collect_reproducibility_metadata(...)
```

Used by all run scripts at startup. Returns a dict matching the
schema at `../../abm-reproducibility-checker/references/manifest_schema.md`.

## What the skill should NEVER do

- Reimplement IBR. Use the `paper_measures.py` module of the case (or
  `flood_ibr_v2.py` / `v3_metrics.py`) and state which denominator and which
  action column the number uses (`references/metrics_definitions.md`).
- Reimplement EHE. Use `action_entropy` from the case's `paper_measures.py`.
- Pool data without checking the manifests' `git_commit` for
  consistency (delegate that to `abm-reproducibility-checker`).
