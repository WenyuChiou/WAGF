# Water Agent Governance Framework (WAGF)

**Check the water decisions of language-model agents before they change your simulation.**

[![Tests](https://github.com/WenyuChiou/WAGF/actions/workflows/test.yml/badge.svg)](https://github.com/WenyuChiou/WAGF/actions/workflows/test.yml)
[![Python tested: 3.10–3.12](https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12-blue)](.github/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)

![WAGF: rules check LLM agents’ water decisions before they change the simulation](docs/figures/wagf-cover.svg)

WAGF is a Python framework for water-resources modellers who put language-model
(LLM) agents into a simulation. It sits between the agents and your water model.
Each proposed decision is checked against rules you write, a rejected decision goes
back to the agent with the reason, and every step is recorded.

[Quickstart](#quickstart) · [Your own model](#connect-your-own-water-model) ·
[Tutorial](docs/tutorial/README.md) · [User Manual](docs/index.md) · [Examples](examples/README.md)

[中文](README_zh.md)

## Why check decisions?

A language-model agent can say that water is very scarce and then ask for more of
it. It can also ask for more than its water right, or for a release the reservoir
cannot supply. Without a check, that decision goes straight into the water model.

This is one decision from the audit record of a real run (gemma3:4b through Ollama,
one simulated water user of the irrigation example). It shows how a check works; it is not a
result:

```text
MohaveValleyIDD, year 2
Attempt 1  water scarcity: H (scarce)   decision: increase_demand
  Blocked: "Demand increase blocked under the rule on increases under scarcity:
  at the start of this decision you judged water to be scarce this year, and a
  larger request when water is scarce draws more from a supply you share with
  other users."
Attempt 2  water scarcity: H (scarce)   decision: maintain_demand   -> approved
```

## How it works

<p align="center">
  <img src="docs/architecture.png" width="640" alt="WAGF framework: the Context Builder gives the LLM agent its state, memory and available actions; the agent proposes a water action; the Parser and Validator check it and send it back with rule feedback if it fails; the final action is executed in the environment, whose events and outcomes enter memory and reflection; the Auditor logs each step">
</p>

| You supply | WAGF does |
|---|---|
| A water model: Python code, a BMI model, recorded files or an external program | Exchanges values with it under a contract that states each value's unit, range and timing, and checks the range |
| The actions an agent can choose | Puts them in the prompt and reads the answer |
| Rules: physical limits, institutional requirements, or the agent's own appraisal | Checks each proposal, returns the reason, retries, then uses your default action |
| A language model, local or cloud | Calls it and records every call, proposal, broken rule and executed action |

## Quickstart

You need **Python 3.10+**. The demo needs no model download, GPU or API key.

**1. Install.** Use the same Python for installation and runs.

```bash
git clone https://github.com/WenyuChiou/WAGF.git
cd WAGF
python -m pip install -e ".[analysis]"
```

On macOS/Linux, use `python3` if `python` is unavailable. The
[setup check](docs/guides/readme_reference.md#check-your-python-setup) confirms the
installation.

**2. Run the demo.** One operator runs a toy reservoir for four years. The operator's
answers are scripted (the built-in **mock model**). Choose a new output directory for
each run.

```bash
python -m broker.run examples/reservoir_control/config/reservoir_agent_types.yaml --model mock --years 4 --seed 42 --output .tmp/readme-reservoir
```

The operator asks to release all of demand each year. In year 3 a rule blocks the
request, because the reservoir would fall below its dead pool. The operator then asks
for half of demand, which is approved and executed:

```text
Block and repair in this run:
Year 3, agent OPERATOR:
  attempt 1  BLOCKED: set_release (requested release_target=0.75) breaks dead_pool_violation: storage_unclamped >= 6.0 does not hold; the model projects storage_unclamped=5.43401 at sub-step 6 of 12 (copy projection).
  attempt 2  APPROVED: set_release at 0.5 of demand
  executed   toy reservoir release target: 0.750 -> 0.375 maf/month
  effect     storage 7.543 maf at year 3, 6.362 maf at year 4 (dead pool 6.000 maf)
```

**3. Read the record.** Open `operator_governance_audit.csv` in the output directory.
The year 3 row has `status` APPROVED, `retry_count` 1 and `failed_rules`
`dead_pool_violation`. `raw/operator_traces.jsonl` keeps the full reason.

**4. Use a real model.** Install and start [Ollama](https://ollama.com), then:

```bash
python -m pip install -e ".[llm,analysis]"
ollama pull gemma3:4b
python examples/single_agent/run_flood.py --model gemma3:4b --years 3 --agents 10 --output results/flood_first_run
```

Cloud models work too; see
[local and cloud models](docs/guides/readme_reference.md#local-and-cloud-models).

## Connect your own water model

One command writes a small working case: a configuration, a prompt, a stand-in water
model (`world.py`) and scripted answers for testing.

```bash
python -m broker.tools.scaffold_domain my_water_model --skills increase_release,maintain_release,decrease_release
python -m broker.tools.validate_prompt examples/my_water_model_demo/config/agent_types.yaml
python -m broker.run examples/my_water_model_demo/config/agent_types.yaml --model mock --years 1 --agents 1
```

Then replace the stand-in parts with your own model, actions and rules:

1. [Add your own domain](docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md): state, prompt, rules and actions.
2. [Coupling guide](docs/COUPLING_CONNECTORS.md): connect an existing simulator.
3. [Governance guide](docs/guides/governance_layers.md): write rules that block or only warn.

Add `--physical-only` to the first command if your agents only choose an action and
do not state an appraisal. If you use a coding assistant such as Claude Code, the
repository has [step-by-step guides](docs/AI_ASSISTED_SETUP.md) for it.

## What you can do with it

- **Compare runs with and without rules.** See
  [what the rules changed](docs/guides/rule_effect_guide.md) in your water model's
  result, and what the agents chose differently.
- **Test how a rule works.** Tell the agent a rule, check it, do both, or do neither,
  one rule at a time. [Rule modes](docs/guides/governance_layers.md)
- **Trace every decision.** Proposed and executed actions, rejected attempts and
  reasons are in one table per agent type. [Audit schema](docs/AUDIT_SCHEMA.md)
- **Give agents a past.** Earlier shortages or floods can enter later prompts.
  [Memory](docs/modules/memory_components.md) · [Reflection](docs/modules/reflection_engine.md)
- **Resume a crashed run.** `python -m broker.run` and the irrigation example can record
  model calls and continue from them; the flood example cannot.
  [Resume tutorial](docs/tutorial/05-resume.md)

## Examples

| Example | How agents and water are linked | Guide |
|---|---|---|
| Toy reservoir | One operator sets releases; storage decides what is possible next year. | [Reservoir README](examples/reservoir_control/README.md) |
| Flood adaptation | One way: floods drive household decisions; households do not change the floods. | [Flood README](examples/single_agent/README.md) |
| Colorado River irrigation | Two ways: users' requests change Lake Mead, and its level changes deliveries and later prompts. | [Irrigation README](examples/irrigation_abm/README.md) |

The [examples gallery](examples/README.md) has a short mock command for the flood and
irrigation cases and lists the other folders.

## Limits

- Passing the rules does not show that agents behave like real water users, or that
  your study's assumptions hold. WAGF checks only what your rules state.
- When retries run out, the default action runs without another check.
- Real-model runs can differ even with the same seed. Compare several seeds.
- The irrigation example uses a simplified stand-in for the Colorado River Simulation
  System (CRSS). Runs with real water users need CRSS data that is not in this
  repository; see [DATA.md](DATA.md).

## Documentation

| Question | Read |
|---|---|
| How do I run, add rules, read the record, couple and resume? | [Tutorial](docs/tutorial/README.md) |
| How do the parts fit together? | [Architecture](ARCHITECTURE.md), [repository map](docs/REPO_MAP.md) |
| Which settings are there? | [Configuration reference](docs/references/yaml_configuration_reference.md) |
| How is an agent told why a proposal was returned? | [Retry feedback guide](docs/guides/retry_feedback_guide.md) |
| How do I design and check a study? | [Experiment design](docs/guides/experiment_design_guide.md), [calibration](docs/guides/calibration_guide.md) |
| How do I set up models and check reproducibility? | [Water modelling reference](docs/guides/readme_reference.md) |
| What if something fails? | [Troubleshooting](docs/guides/troubleshooting_guide.md) |

## How to cite

The package version is 0.7.0. Cite the software, and record the version and commit you
used:

```bibtex
@software{wagf,
  author  = {Chiou, Wenyu and Yang, Y. C. Ethan},
  title   = {Water Agent Governance Framework (WAGF)},
  year    = {2026},
  version = {0.7.0},
  url     = {https://github.com/WenyuChiou/WAGF}
}
```

The published studies that the examples build on are in the
[reference guide](docs/guides/readme_reference.md#related-publications).

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) and the
[broker invariants](broker/INVARIANTS.md) first. In a bug report, include your command,
configuration and error output. Development checks are in
[testing and reproducibility](docs/guides/readme_reference.md#testing-and-reproducibility).

## License

[MIT](LICENSE).
