# What did the rules change? Splitting the effect of rules

You ran a coupled case twice, once with the rules and once without them, and the
water result differs. Two things can cause that difference:

1. the rules stopped some choices, or
2. the agents of the two runs chose differently.

`broker.tools.rule_effect_split` tells the two apart. It calls no language model: it
runs the case's own water model again with the choices the two runs recorded.

## Run it

```bash
python -m broker.tools.rule_effect_split \
    examples.irrigation_abm.analysis.rule_effect_case:IrrigationCase \
    --pair RUN_WITH_RULES RUN_WITHOUT_RULES
```

The first argument is the case's adapter (`package.module:Class`). Repeat `--pair` for
more seeds; the tool then adds the mean over the pairs. The table goes to standard
output as CSV, so redirect it to a file to keep it. The two run folders are only read.

## Read the table

There is one line per pair and measure:

| Column | Meaning |
|---|---|
| `without`, `with_rules` | The measure in each of the two runs |
| `difference` | `with_rules - without` |
| `rule:<id>` | Change when only this rule is on and the recorded choices of the run without rules stay the same |
| `all_rules` | The same with all the rules on |
| `choices` | The rest: `with_rules - all_rules` |

`difference = all_rules + choices` always holds. The `rule:` columns do not have to add
up to `all_rules`, because two rules can stop the same choice.

A blocked choice becomes the case's default action, as in a run whose retries ran out.
In a run an agent is asked again first, so a large `choices` value can mean that the
agents found something better, or worse, than the default action.

**The split has three limits.**

- `all_rules` keeps the choices fixed. An agent that sees a fuller reservoir might have
  chosen differently; that response is part of `choices`.
- One pair is one draw. Language-model runs differ from each other at the same seed, so
  compare several seeds before you read a small number.
- A rule that both runs enforced stays on in every replay and gets no column.

## When the tool refuses

The tool first replays each run with its own choices and compares the result with that
run's log. If the two differ by more than the adapter's tolerance, it stops with exit code
2 and prints the size of the error. The same happens when the two runs have different
setups, different agents or years, or when the first run does not enforce every rule of
the second and at least one more.

The tool prints a note when the run with rules carried out a choice that breaks a rule.
Then either the adapter states the rule differently from the run's own check, or the run
lets a proposal through when retries run out (`on_retry_exhausted: keep_proposal`).

## Write an adapter for your case

An adapter is one class with the members of `ReplayCase` in
`broker/experiments/rule_effect.py`:

| Member | What it gives |
|---|---|
| `rules`, `default_choice`, `tolerance` | The rule ids, what a blocked choice becomes, and the largest accepted error per logged value |
| `load(run_dir)` | A `RecordedRun`: setup, enforced rules, choices per step, logged values |
| `start(setup, rules)` | A new model |
| `begin_step`, `carry_out`, `end_step` | One step of the model, in the order the run used |
| `breaks(...)` | Whether a choice breaks a rule in the replayed model's present state |
| `outcomes(model)`, `summary(outcomes)` | The values to compare with the log, and the numbers to split |

Two complete adapters are in the repository:
`examples/reservoir_control/rule_effect_case.py` (one operator, a toy reservoir) and
`examples/irrigation_abm/analysis/rule_effect_case.py` (78 farm agents, two reservoirs).
Read the enforced rules from the run's own manifest with `enforced_rule_ids`
(`broker/governance/rule_modes.py`), not from the YAML file, which may have changed
since; it leaves out rules set to `off` or `told` and rules that `governance.advise`
turned into advice. Let `load` raise when a run used a rule the adapter does not know.

Record a choice the way the model reads it. An action such as "keep the last release"
must stay that action: written down as the number it had in the run, it would undo what a
rule changed earlier in the replay, and the check against the run's own log cannot see it.

The model must return the same result for the same choices. A model that draws random
numbers needs a seed for each draw that does not depend on earlier choices.

## Related

- [Governance layers](governance_layers.md) — `rule_modes`: tell an agent a rule, check
  it, or both. `broker.tools.rule_mode_report` counts how often each rule was broken.
- [Ablation guide](ablation_guide.md) — what one part of the prompt changes. That one
  does call the language model.
