# How a decision runs

> Read [`ARCHITECTURE.md`](../../ARCHITECTURE.md) first for the overall shape. This page
> follows one decision through the code. For where things live, see
> [`docs/REPO_MAP.md`](../REPO_MAP.md).

![WAGF framework: the Context Builder gives the LLM agent its state, memory and available actions; the agent proposes a water action; the Parser and Validator check it and send it back with rule feedback if it fails; the final action is executed in the environment, whose events and outcomes enter memory and reflection; the Auditor logs each step](../architecture.png)

The agent only proposes. It sees what the prompt shows and cannot change the water model.
State changes in one place, when the simulation executes the action.

---

## The steps in code

`ExperimentRunner.run` (`broker/core/experiment_runner.py`) advances the water model, then
calls `SkillBrokerEngine.process_step` (`broker/core/skill_broker_engine.py`) for each agent.

| Step | What happens | Code |
|---|---|---|
| 1. Prompt | The context builder collects the agent's state, its memories and the environment signals, adds the allowed actions, and fills your prompt template. | `broker/components/context/`, `broker/components/memory/` |
| 2. Proposal | The language model answers. The answer is parsed into a `SkillProposal`; an unreadable answer is asked again. | `broker/utils/model_adapter.py`, `broker/core/_retry_loop.py`, `broker/interfaces/skill_types.py` |
| 3. Rules | The checks below run on the proposal. A rule with `level: ERROR` blocks it. A rule with `level: WARNING` is recorded and does not block. | `broker/validators/`, `broker/governance/` |
| 4. Retry | A blocked proposal returns to the agent with the reason, up to `max_retries` times. | `broker/core/_retry_loop.py` |
| 5. Default action | When no retries are left, `on_retry_exhausted` decides. With `default`, the registry's `default_skill` is used. | `broker/core/skill_broker_engine.py`, `broker/components/governance/registry.py` |
| 6. Execute | The simulation's `execute_skill` applies the action. With a coupling contract, the values are range-checked before and after. | your world module, `broker/coupling/adapter.py` |
| 7. Record | One audit row and one full trace are written per decision, and the executed action enters the agent's memory. | `broker/components/analytics/audit.py` |

### Order of the checks

1. Format and required fields, then whether the action is one the agent type may choose.
2. `identity_rules`: what the agent's state allows, such as physical or institutional limits.
3. `thinking_rules`: whether the action fits the agent's own appraisal in the same answer.
4. Python checks you register, including the coupling contract's look-ahead check.
5. The action's `output_schema` and `preconditions` in `skill_registry.yaml`.

Steps 1 to 3 are in `broker/validators/agent/agent_validator.py`, which also runs the numeric
limits in `validation_rules` after step 3 and, when turned on, a check that the agent can pay
for the action. How to choose between a
blocking and a non-blocking rule: [Governance layers](../guides/governance_layers.md). What
the agent is told on a retry: [Retry feedback](../guides/retry_feedback_guide.md).

---

## What always holds

1. **The agent only proposes.** It has no access to hidden state and cannot execute anything.
2. **The rules never change state.** They pass a proposal or block it.
3. **Only the simulation changes state**, in `execute_skill` and in its own yearly step.
4. **Every decision is recorded**, whether it passed, was corrected, or ended in the default action.

A run with the mock model repeats exactly for the same seed. A real language model may not;
report several seeds. The contracts that tests enforce are in
[`broker/INVARIANTS.md`](../../broker/INVARIANTS.md).

---

## What a record looks like

This is a shortened trace from the reservoir demo in the README (mock model, year 3), where a
release was blocked and then corrected. The file is `raw/operator_traces.jsonl` in the output
folder.

```json
{
  "year": 3,
  "agent_id": "OPERATOR",
  "model": "mock",
  "initial_skill": "set_release",
  "attempt_skills": "set_release|set_release",
  "attempt_failed_rules": "dead_pool_violation|",
  "validation_issues": [
    {
      "validator": "dead_pool_violation",
      "rule_id": "dead_pool_violation",
      "errors": [
        "set_release (requested release_target=0.75) breaks dead_pool_violation: storage_unclamped >= 6.0 does not hold; the model projects storage_unclamped=5.43401 at sub-step 6 of 12 (copy projection)."
      ]
    }
  ],
  "skill_proposal": {
    "skill_name": "set_release",
    "magnitude_pct": 0.5
  },
  "approved_skill": {
    "skill_name": "set_release",
    "status": "APPROVED",
    "mapping": "set_release"
  },
  "executed_skill": "set_release",
  "outcome": "RETRY_SUCCESS",
  "retry_count": 1
}
```

Every column and field: [Audit schema](../AUDIT_SCHEMA.md).
