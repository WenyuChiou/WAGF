# WAGF metric definitions (canonical implementations)

Every metric used by this skill cites the production implementation.
Never reimplement; always import or shell out. Read the module docstring of the
function you call before you describe its formula.

> **Where the code is.** The analysis modules are under `examples/`. The run
> outputs they read (`examples/*/results/`) are gitignored and are not in a
> clone; a run you make yourself creates them.

State these three choices whenever you report an IBR, because each one moves
the number:

| Axis | The choices |
|---|---|
| **Denominator scope** | every executed decision / only decisions where a rule applies given the stated appraisal |
| **Action column** | the last proposal after retries / what actually executed |
| **Appraisal label** | the label first stated in the first answer / a later or final label |

`yearly_decision` (simulation log) and `final_skill` (audit csv) record the
agent's last proposal after the retry loop. On a `status == REJECTED` row the
broker executes the registry default instead. Use the executed-skill columns
that the modules below read when you need "what happened".

---

## IBR (appraisal-action inconsistency)

One sentence, both domains: the share of decisions whose action contradicts a
behavioural rule that applies given the agent's own reported appraisal. The
code calls it IBR.

### Flood

Modules: `examples/single_agent/analysis/paper_measures.py` and
`examples/single_agent/analysis/flood_ibr_v2.py`.

`paper_measures.py` (`ibr_summary`, `rule_flags`) judges every executed decision
on the labels first stated in the answer:

```
R1  do_nothing      and threat in {H, VH} and coping in {M, H, VH}
R3  relocate        and threat in {VL, L}
R4  elevate_house   and threat in {VL, L}
R5  elevate_house   and the house was already elevated   (institutional rule)
```

The reported IBR is `behavioural_ibr_pct` (equal to `ibr_pct`): R1, R3 and R4
only. The wider column `any_rule_flag_executed_pct` also counts R5 and is not
the IBR. A label that was never stated is a non-match; the module reports how
many decisions never stated their constructs.

`flood_ibr_v2.py` (`ibr_metrics`, `compute_flood_ibr_v2`,
`aggregate_over_seeds`) is the shared IBR family that reads the audit csv with
all attempts. Its module docstring defines the denominator and the proposal it
judges.

### Irrigation

Modules: `examples/irrigation_abm/analysis/paper_measures.py` and
`examples/irrigation_abm/analysis/v3_metrics.py` (`ibr_metrics`).

`paper_measures.py` counts two behavioural rules over every executed decision,
judged on the first-stated water-scarcity appraisal (WSA):

```
TR1  high scarcity and an increase
TR3  low scarcity and a decrease
```

The reported IBR is `behavioural_ibr_pct` (equal to `ibr_pct`). The wider
`any_rule_flag_pct` is the union of all six rules (the two above plus the four
limits `supply`, `limit`, `right`, `floor`); it is not the IBR. The four limits
are separate crossing rates (`supply_count`, `limit_count`, `right_count`,
`floor_count`).

`v3_metrics.py::ibr_metrics` is the underlying IBR of the v3 metrics: each
agent-year counts once, judged on the last parsed attempt against the WSA first
stated, over all decisions. Its docstring and `examples/irrigation_abm/docs/v3_metrics.md`
give the details.

### Caveats that belong with any IBR number

- **The appraisal is post-treatment.** It is emitted by the same LLM call as the
  action, in the arm being treated. A contrast conditioned on it does not
  identify a causal effect. Prefer a denominator fixed by design (every
  executed decision) when comparing governed and no-validator runs.
- **Do not "fix" a denominator by dropping physically impossible proposals.**
  Being at a limit can itself be an effect of the treatment; report the
  concentration instead of re-estimating on it.
- State the aggregation: one rate per seed, then the median and range across
  seeds, or a pooled rate. They differ.

---

## EHE (Effective Heterogeneity Entropy)

```
EHE = H(action distribution) / log2(k)
      H = -sum p_i log2 p_i over the executed actions
      k = size of the case's action interface
```

- Flood: `examples/single_agent/analysis/paper_measures.py::action_entropy`,
  k = 4 (do_nothing, buy_insurance, elevate_house, relocate). It also returns
  the action shares.
- Irrigation: `examples/irrigation_abm/analysis/paper_measures.py::action_entropy`,
  k = 3 (increase, keep, decrease). It also returns the action shares.

Both read executed actions and return `ehe` as a fraction between 0 and 1.
Aggregate one EHE per seed, then take the median and range. Do not average
yearly values and then take a mean. EHE of 0 means every decision was the same
action. See `docs/tutorial/06-measures.md` for a worked run.

Direction convention: state it. For example, "governed minus no-validator" for
EHE and "no-validator minus governed" for IBR gives a positive number when
validators reduced IBR.

---

## Other metrics

- **Rejection rate**: fraction of decisions with `status != "APPROVED"`.
  Read `household_governance_audit.csv:status`. One row per agent-year; retries
  are collapsed into `retry_count`, never separate rows.
- **Retry rate**: fraction with `retry_count > 0`. **Mean retries**: mean of
  `retry_count`.
- **Across-seed summary**: report the median and the range (min-max) across
  seeds. Give a paired test or a confidence interval only if the user asks, and
  check first that the seeds are matched between the two arms.

## What this skill does NOT compute

- **Cohen's d** and **bootstrap CIs**: no module in the repo computes them for
  this skill; say so and ask.
- **Construct-action coherence rate**: out of scope.
- **WAGF Coherence Index**: does not exist; refuse if asked.
