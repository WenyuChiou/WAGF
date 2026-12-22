# WAGF governance modes (per domain)

New cases run via `python -m broker.run CONFIG --governance PROFILE` (`broker/run/_entry.py`); the single-agent flood and irrigation runners (`examples/single_agent/run_flood.py`, `examples/irrigation_abm/run_experiment.py`) select modes via `--governance-mode`; the multi-agent flood runner (`examples/multi_agent/flood/run_unified_experiment.py`) has no `--governance-mode` and runs `strict` unless `--disable-governance` is given. The skill must NOT include a mode in the
matrix that is not configured in the domain's `agent_types.yaml`.

## Single-agent flood (`examples/single_agent/`)

Source: `examples/single_agent/agent_types.yaml`

| Mode | Description | When to use |
|------|-------------|-------------|
| `strict` | Full governance: PMT R1/R3/R4 + epistemic guardrails + retry. Default. | Headline experiment arm |
| `disabled` | All validators OFF; agent acts on first proposal. No validator. | Ablation baseline |

Result-tree convention: one folder per (model, condition, seed) under
`examples/single_agent/results/<your_experiment_name>/`. Name the folders
yourself and record the pattern in the matrix (`run_dir_pattern`).

## Irrigation (`examples/irrigation_abm/`)

Source: `examples/irrigation_abm/config/agent_types.yaml`

| Mode | Description | When to use |
|------|-------------|-------------|
| `strict` | Full governance pipeline (12 validators per Methods). | Headline arm |
| `disabled` | Validators OFF. Run via `run_ungoverned_experiment.py`. | Baseline |

Result-tree convention: one folder per (model, condition, seed) under
`examples/irrigation_abm/results/`. Name the folders yourself, embed the
model, the condition, the seed and the code commit, and record the pattern in
the matrix.

## Multi-agent flood (`examples/multi_agent/flood/`)

Source: `examples/multi_agent/flood/config/ma_agent_types.yaml`

| Mode | Description |
|------|-------------|
| Group_A | Default-prompt baseline (no structured prompts). |
| Group_B | Window memory (ARCHIVED — never reference). |
| Group_C | Full governance pipeline. |
| Group_C_no_ETB | Ablation: extreme-threat block disabled. |
| Group_C_disabled | All validators OFF. |

Result-tree convention: one folder per (model, group, seed) under the
example's `results/` folder; name the folders yourself and record the pattern
in the matrix.

## How the skill should pick modes

The minimum useful matrix is `[strict, disabled]` per model — this
gives the headline governance-effect contrast.

For an ablation study, add:
- `Group_C_no_ETB` (flood MA only) — isolates the ETB rule's
  contribution.
- domain-specific named ablations from the YAML's
  `ablation_modes` section.

For prompt-level ablation, do NOT include in this matrix; that is a
separate experiment (and 2026-04-19 confirmed it is sensitive to
silent flag drift).

## How to enumerate available modes for a domain

```bash
python -c "
import yaml
cfg = yaml.safe_load(open('examples/single_agent/agent_types.yaml'))
profiles = cfg.get('global_config', {}).get('governance_profiles', {})
print(list(profiles.keys()))
"
```

If the domain config does not declare an explicit profile list, check the
`governance:` block in `agent_types.yaml` (used by `python -m broker.run --governance PROFILE`) or, for the example runners, fall back to the `--governance-mode` choices in their runner script. Refuse to use any mode not
present in either source.
