# Irrigation arms with the simple prompt

One folder for every simple-information arm. The governance mode picks the arm, and the mode also decides whether the beneficial-use limit is on: the limit is on when the profile lists the `beneficial_use_limit` rule. From the repository root, pass both flags to the irrigation runner.

```text
--governance-mode <mode> --config-dir examples/irrigation_abm/config_variants/simple
```

| Arm | Command flags | Behavioural rules (TR1, TR3) | State rules: supply rule | State rules: beneficial-use limit | Always on: water right, floor |
|---|---|---|---|---|---|
| strict | `--governance-mode strict` | on | on | on | on |
| placebo | `--governance-mode strict --retry-feedback-mode placebo` | on | on | on | on |
| silent | `--governance-mode strict --retry-feedback-mode silent` | on | on | on | on |
| feasibility_only | `--governance-mode feasibility_only` | off | on | on | on |
| disabled | `--governance-mode disabled` | off | off | off | on |
| use_limit_only | `--governance-mode use_limit_only` | off | off | on | on |

Every command also carries `--config-dir examples/irrigation_abm/config_variants/simple`.

[Agent settings](agent_types.yaml) select the [simple decision template](prompts/irrigation_farmer.txt).
See [configuration overrides](NOTES.md) for the differences from the base irrigation config.
