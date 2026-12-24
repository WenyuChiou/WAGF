# YAML Configuration Reference

> **Water Agent Governance Framework (WAGF) v2**
>
> This reference documents the two YAML configuration files required for every
> WAGF experiment: **`agent_types.yaml`** (agent behavior, governance, parsing)
> and **`skill_registry.yaml`** (action space, preconditions, institutional
> constraints).  For end-to-end usage patterns see
> [Experiment Design Guide](../guides/experiment_design_guide.md).

---

## Table of Contents

1. [Overview](#1-overview)
2. [Part 1 -- agent_types.yaml](#2-part-1----agent_typesyaml)
   - [global_config](#21-global_config) (including `global_config.run`)
   - [Parameter table](parameter_table.md) (generated: every number, its range and its defaults)
   - [shared](#22-shared)
   - [Agent Type Blocks](#23-agent-type-blocks)
   - [Governance Rules](#24-governance-rules)
3. [Part 2 -- skill_registry.yaml](#3-part-2----skill_registryyaml)
   - [Skill Definition Fields](#31-skill-definition-fields)
   - [default_skill](#32-default_skill)
   - [Institutional Constraints](#33-institutional-constraints)
   - [Conflict and Dependency Declarations](#34-conflict-and-dependency-declarations)
4. [Cross-Reference: Loading Logic](#4-cross-reference-loading-logic)
5. [Complete Minimal Example](#5-complete-minimal-example)

---

## 1. Overview

Every WAGF experiment requires two YAML files passed at initialization:

| File | Purpose | Loaded by |
|------|---------|-----------|
| `agent_types.yaml` | Agent prompts, parsing, governance rules, memory, LLM params | `AgentTypeConfig.load(path)` in `broker/utils/agent_config.py` |
| `skill_registry.yaml` | Available skills (action space), preconditions, constraints | `SkillRegistry.register_from_yaml(path)` in `broker/components/governance/registry.py` |

Both files are loaded with `yaml.safe_load()` using UTF-8 encoding. YAML parse
errors surface with line-number diagnostics.

---

## 2. Part 1 -- agent_types.yaml

The `agent_types.yaml` file is a single YAML document containing several
top-level keys:

```
global_config:   # Framework-wide defaults
shared:          # Shared definitions (rating scale, response format)
<agent_type>:    # One block per agent type (e.g., household_owner)
governance:      # Governance rule profiles (strict / relaxed / disabled)
metadata:        # Optional version metadata
```

### 2.1 global_config

Framework-wide defaults that apply to all agent types unless overridden at the
agent-type level.

#### 2.1.0 global_config.run

Read by `python -m broker.run CONFIG`. Every key is optional, command-line flags override it, and an unknown key is refused.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `world`, `agents`, `social`, `coordinator`, `hooks`, `validators`, `mock` | string `module:function` | none | Python slots; the function takes `ctx`. A YAML slot may import only modules inside the case folder. |
| `model` | string | `mock` | Model name |
| `years`, `agent_count`, `workers` | int | 1 | Years, agents for a single agent type (mutually exclusive with `population`), workers |
| `population` | mapping `agent_type: int` | none | Multi-type population counts (allows `0` or omitted roles for ablations with total >= 1; mutually exclusive with `agent_count` and `--agents`; distinct from `global_config.governance.population`) |
| `seed` | int | 42 | Simulation seed |
| `governance` | string | `default` | Governance profile |
| `strict_keys` | bool | `false` | Refuse the YAML, with exit code 2, when it holds a key no code reads. `--strict-keys` and `--no-strict-keys` override it. Without it the same keys are only logged, once per file and key. |
| `output` | string | `results/<config file name>` | Output folder, relative to the case folder |
| `skill_registry` | string | `skill_registry.yaml` | Registry file, relative to this YAML's folder |
| `phase_order` | list of lists | none | Multi-agent only: agent types per phase |

Slots, the import rule and defaults are explained in the [new-domain guide](../guides/HOW_TO_ADD_A_NEW_DOMAIN.md#running-a-case-python--m-brokerrun).

#### 2.1.1 global_config.memory

Controls the sliding-window episodic memory system.

These fields are read by the engines the case runners build, and by `python -m broker.run`, which builds the engine `engine_type` names for the whole run:

- `window` (the default): the prompt gets the most recent `retrieval_top_k` memories (the agent type's `memory` block, §2.3, default 3). Only `window_size` below applies, and only when written: it then caps how many memories the engine keeps, so the prompt holds the smaller of `window_size` and `retrieval_top_k`. Without it the engine keeps the last 100.
- `humancentric`: the prompt gets the `window_size` most recent memories plus the `top_k_significant` most important long-term ones; `retrieval_top_k` does not apply. `broker.run` passes window_size 3, top_k_significant 2 and ranking_mode `legacy` unless the YAML sets them, and seeds the engine with the run seed unless `seed` is set. The other keys below, and the weights `W_recency`, `W_importance`, `W_context`, are passed to the engine as written.

`broker.run` refuses any other `engine_type` (`universal` needs the multi-agent flood runner; `importance` and `hierarchical` are deprecated), refuses `decay_by_calendar_year: true` (it needs a year on every memory, and the decision memories `broker.run` writes carry none), and records the engine and its settings under `memory` in `broker_run.json`.

Every number in this block, its range and the default each piece of code applies is in the generated
[parameter table](parameter_table.md). Where two pieces of code apply different defaults, the table lists both;
the defaults below are the ones the engines apply when built directly.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `engine_type` | string | No | `"window"` | Memory engine. On `broker.run`: `window` or `humancentric` (`human_centric` is accepted too) |
| `window_size` | int | No | 3 | Number of recent time-steps retained in working memory. 3 in the engines, in `get_global_memory_config` and on `broker.run`; the registry factories (`create_memory_engine`) pass 5. On `broker.run` the window engine applies it only when written (see above) |
| `consolidation_threshold` | float | No | 0.6 | Importance score above which a memory is consolidated to long-term store |
| `consolidation_probability` | float | No | 0.7 | Probability of consolidation when threshold is met |
| `top_k_significant` | int | No | 2 | Number of most-significant memories surfaced per retrieval |
| `decay_rate` | float | No | 0.1 | Exponential decay rate for memory importance over time |
| `arousal_threshold` | float | No | 2.0 | Universal engine only: a stimulus whose surprise score exceeds this switches the engine to its slow, deliberate mode. It is compared with an unbounded surprise score, so it is not a fraction (99.0 keeps every year in the fast mode). The universal engine defaults to 2.0 and `HumanCentricMemoryEngine` to 0.5 |
| `ema_alpha` | float | No | 0.3 | Exponential moving average smoothing factor for arousal tracking |
| `stimulus_key` | string | No | (none) | Environment variable key that drives arousal (e.g., `flood_depth_m`) |
| `ranking_mode` | string | No | `"legacy"` | Memory ranking strategy of `HumanCentricMemoryEngine` (the universal engine defaults to `"weighted"`). Valid values: `legacy` and `weighted`; any value other than `legacy` runs weighted |

**Example:**

```yaml
global_config:
  memory:
    window_size: 5
    consolidation_threshold: 0.6
    consolidation_probability: 0.7
    top_k_significant: 2
    decay_rate: 0.1
```

**Other memory keys.** These are read when the engine or the prompt builder is built, and each is off or absent
unless written. Defaults are the constructor defaults of `HumanCentricMemoryEngine` unless another symbol is named.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `retrieval_top_k` | int | 3 | Agent-type `memory` block. Memories put in the prompt (`broker/components/context/providers.py (DEFAULT_RETRIEVAL_TOP_K)`) |
| `composed_retrieval` | bool | off | Agent-type `memory` block. With `true` and an engine in `legacy` ranking, the block's `window_size` and `top_k_significant` are passed to retrieval (recent window plus most significant long-term items) instead of a flat `retrieval_top_k` (`MemoryProvider.provide`) |
| `display_order` | `salience`, `engine` or `chronological` | `salience` | Agent-type `memory` block. `salience` sorts the prompt's memory lines by importance. `engine` prints them in the order the memory engine returned them (with composed retrieval: significant lines, then the recent window oldest first, then the latest reflection). `chronological` prints memories oldest first by their stored `year`, then reflections and memories stored without a year, in the order the engine returned them; when no memory has a year, the order in which they were stored is used. It changes the order only, not which memories are shown. It needs an engine that returns the year (`humancentric`); one that returns plain text raises. Any other value raises (`MemoryProvider.display_order`, `TieredContextBuilder._format_memory_for_context`) |
| `consolidation_threshold`, `consolidation_probability`, `decay_rate` | float | 0.6, 0.7, 0.1 | See the table above |
| `forgetting_threshold` | float | 0.2 | Importance below which a memory may be forgotten |
| `max_working`, `max_longterm` | int | 0 | Capacity of the working and long-term stores; 0 means unlimited |
| `W_relevance`, `W_interference`, `interference_cap` | float | 0.0, 0.0, 0.8 | Weights of query relevance and of the interference penalty (0 switches each off), and the cap on the penalty |
| `deterministic_consolidation` | bool | false | An item at or above `consolidation_threshold` always enters long-term memory (no random draw) |
| `decay_ignore_emotion` | bool | false | Every memory decays at the bare `decay_rate`, whatever its emotion |
| `decay_by_calendar_year` | bool | false | Age is the difference in the memory's `year` metadata, not the stored-item count; every memory must carry a numeric `year` or the engine raises |
| `reflection_slot` | string | none | `separate` keeps the latest reflection in its own slot after the event slots |
| `significant_tie_break` | string | `earlier` | `earlier` or `recent`: which of two equally important items is kept |
| `recall_skip_key` | string | none | Metadata key that marks memories to skip on recall; `legacy` ranking only |
| `reserve_types` | map or list | none | Weighted ranking only: retrieval slots reserved per memory `type` |
| `emotional_weights`, `source_weights`, `emotion_keywords`, `source_patterns` | map | built-in banks | Domain emotion and source tables for importance scoring |
| `rejection_line_style`, `runner_decision_line` | string, bool | see §2.3 | Yearly memory line written by the runner |

`max_prompt_tokens` is not a YAML key. It is the `max_prompt_tokens` argument of `TieredContextBuilder`
(`broker/components/context/tiered.py`, default 16384): a prompt whose token estimate is above it is refused.
No runner reads it from a YAML file.

**Defaults by entry point.** The same name has different defaults in different entry points; none of these
were changed. `-` means the entry point does not pass the value, so the engine's own default applies (shown in the
last row). The generated [parameter table](parameter_table.md) has the full per-code list.

| Entry point | `window_size` | `top_k_significant` | `arousal_threshold` | `ranking_mode` | reflection `importance_boost` |
|-------------|---------------|---------------------|---------------------|----------------|------------------------------|
| `broker.run` (`broker/run/_memory.py`: `HUMANCENTRIC_DEFAULTS`, `REFLECTION_DEFAULTS`) | 3 (window engine: keeps 100 unless written) | 2 | - | `legacy` | 0.9 |
| `ExperimentBuilder` API | the engine you pass in; with none, `WindowMemoryEngine(window_size=3)` in `build` | - | - | - | the `ReflectionEngine` you pass in |
| `examples/single_agent/run_flood.py` (`--window-size`, `--memory-ranking-mode`) | 5 (CLI) | 2 | humancentric: -; universal: 0.5 (`arousal_threshold` of the household memory block) | `legacy`; universal engine passes `dynamic` | 0.9 (`insight_importance_boost` default in the runner) |
| `examples/multi_agent/flood/run_unified_experiment.py (build_memory_engine)` | 5 (humancentric), 3 (window) | 2 (humancentric), 3 (hierarchical) | humancentric: -; universal: 1.0 | `weighted` | 0.9 (`ReflectionEngine` default; `lifecycle_hooks.py` passes none) |
| `examples/irrigation_abm/run_experiment.py` | the `irrigation_farmer.memory` block, else `--window-size` (5) | block, else `global_config.memory`, else 2 | - | block, else `weighted` (the YAML sets `legacy`) | 0.9 |
| `HumanCentricMemoryEngine` / `UniversalCognitiveEngine` / `ReflectionTriggerConfig` own defaults | 3 / 3 / - | 2 / 2 / - | 0.5 / 2.0 / - | `legacy` / `weighted` / - | - / - / 0.85 |
| registry factories (`create_memory_engine`) | 5 | 2 (hierarchical: 3) | - | `legacy` | - |

**Social feeds.** `global_config.social_feeds` is read only by `examples/multi_agent/flood/run_unified_experiment.py`
(through `broker/components/social/feed_flag.py (resolve_social_feeds_enabled)`).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enable` | bool | the domain pack's `social_feeds_default_enabled()` (`false` for flood) | Switches the social media provider on; a written value, including `false`, wins over the pack |
| `top_k` | int | 5 | Most posts shown to an agent per decision |
| `half_life_years` | float | 2.0 | Years after which a post counts half as much |

#### 2.1.2 global_config.cognitive_config

**No code reads this block.** It is kept in some multi-agent YAML files, but editing it changes nothing; the
arousal settings that take effect are `arousal_threshold`, `ema_alpha` and `stimulus_key` under `memory`.
`AgentTypeConfig.load(strict_keys=True)` reports it as an unknown key. The table below describes what the
block was meant to hold.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `stimulus_key` | string | Yes | -- | State field that drives cognitive arousal |
| `arousal_threshold` | float | No | 1.0 | Threshold above which arousal triggers reflection |
| `ema_alpha` | float | No | 0.3 | EMA smoothing factor |
| `engine` | string | No | `"universal"` | Cognitive engine type. Valid values: `universal`, `window` |

**Example:**

```yaml
global_config:
  cognitive_config:
    household_owner:
      stimulus_key: flood_depth_m
      arousal_threshold: 1.0
      ema_alpha: 0.3
      engine: universal
```

#### 2.1.3 global_config.reflection

Controls the periodic reflection subsystem where agents synthesize lessons
from accumulated memories.

The case runners read this block, and `python -m broker.run` reads it when
`enabled` is true; without `enabled: true` the block changes nothing on
`broker.run`. There, after the case's own `post_year` hook, each agent whose
turn it is (every `interval` years, and in a year it ran a skill listed in
`triggers.decision_types`) gets one reflection prompt built from its retrieved
memories (earlier reflections are left out before the retrieval limit, so
they never take the place of another memory), its agent type's `questions` and, at
the top, `persona_instruction`. The reply is stored as the memory
`Reflection (year N): ...` with importance `importance_boost`, so the
humancentric engine keeps it in long-term memory, and is logged in
`reflection_log.jsonl`. The reply comes from the model the agent type's
decisions use (its `llm_params.model`, else `--model`), and is a fixed line
when that is the mock model. A
failed model call is counted and the run goes on. `broker_run.json` records
the settings under `reflection`, with how many reflections were stored, how
many replies were too short to store and how many calls failed.

The single-agent flood and irrigation case runners require `year_outcome`,
`year_lines`, `program_facts` and `lesson_no_numbers` to be true at startup.
Each reflection call covers one agent. Irrigation also requires subbasin supply.

On `broker.run` these are refused when `enabled` is true: `batch_size` other
than 1, `triggers.crisis: true`, `triggers.periodic_interval` (use `interval`),
`triggers.institutional_threshold`, the grounded-reflection keys
(`year_outcome`, `year_lines`, `program_facts`, `lesson_no_numbers`) and
`keep_latest_only` with the window engine. `method` is not read by any runner;
the case runners read the `triggers` sub-block only through
`ReflectionEngine.load_trigger_config`, which no runner calls.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enabled` | bool | No | false | `broker.run` runs reflection only when true |
| `interval` | int | No | 1 | Reflect every N time-steps |
| `batch_size` | int | No | 10 | Number of agents that reflect in one model call (`broker.run`: only 1) |
| `importance_boost` | float | No | 0.9 | Importance score assigned to reflection-generated memories. 0.9 in `get_reflection_config`, `ReflectionEngine` and `broker.run`; `ReflectionTriggerConfig.importance_boost` (read by `load_trigger_config`) defaults to 0.85 |
| `keep_latest_only` | bool | No | false | Storing a new reflection first removes the agent's earlier ones (needs the humancentric engine) |
| `persona_instruction` | string | No | (none) | System instruction for persona-aware reflection prompts |
| `topic` | string | Yes, when reflection is on, for the one-agent reflection (single-agent flood and irrigation runners, `broker.run`, scaffolded domains) | (none) | Two nouns naming what the agent faces and what it decides about, with no action verb or direction (e.g. `floods and your home`). The framework asks "What do your recent years tell you about <topic>?". Resolved from the agent-type block, then `global_config`, then `shared` |
| `questions` | list[string] | No | [] | Guiding questions for the batch and personalized reflection prompts (multi-agent flood, `governed_flood`). Retired on the one-agent paths and `broker.run` on 2026-11-27: there it raises an error naming tag v0.7.0 |
| `year_outcome`, `year_lines`, `program_facts`, `lesson_no_numbers` | bool | No | false | Grounded-reflection options, read through `get_reflection_config` (`GROUNDING_KEYS` in `broker/components/cognitive/reflection.py`): `year_outcome` shows the reflection the period's own settled outcome, `year_lines` lists the input one line per period, `program_facts` has the program write the key periods so the model writes only the lesson, `lesson_no_numbers` retries once and then drops a lesson that names a year or number. Each must be a YAML bool. `broker.run` refuses them |
| `method` | string | No | `"hybrid"` | Reflection strategy, read by `ReflectionEngine.load_trigger_config`. Valid values: `hybrid`, `periodic`, `crisis`. The single-agent flood and irrigation runners and `broker.run` reflect every `interval` and do not read it |
| `triggers` | object | No | {} | Trigger conditions (see sub-table below), read by `load_trigger_config`. The single-agent flood and irrigation runners do not use it; `broker.run` reads only `triggers.decision_types` (also reflect in a year the agent ran one of those skills) and refuses the other trigger keys |

**Trigger sub-fields** (`global_config.reflection.triggers`):

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `crisis` | bool | No | true | Enable crisis-triggered reflection (`broker.run`: only `false`) |
| `periodic_interval` | int | No | 5 | Reflect every N time-steps (periodic trigger) |
| `decision_types` | list[string] | No | [] | Skill names that trigger post-decision reflection (`broker.run`: the agent reflects at the end of a year in which one of these skills ran) |
| `institutional_threshold` | float | No | 0.05 | Policy change magnitude that triggers reflection |

**Example:**

```yaml
global_config:
  reflection:
    interval: 1
    batch_size: 10
    importance_boost: 0.9
    method: hybrid
    triggers:
      crisis: true
      periodic_interval: 5
      decision_types: [elevate_house, buyout_program]
      institutional_threshold: 0.05
```

#### 2.1.4 global_config.llm

LLM invocation parameters applied globally (can be overridden per agent type
via `llm_params`).

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `model` | string | No | (CLI override) | Model identifier (typically overridden at the command line) |
| `temperature` | float | No | unset (not sent) | Sampling temperature; provider/model default when omitted |
| `top_p` | float | No | unset (not sent) | Nucleus sampling probability; provider/model default when omitted |
| `top_k` | int | No | unset (not sent) | Top-k sampling parameter; provider/model default when omitted |
| `num_ctx` | int | No | 16384 | Context window size in tokens |
| `num_predict` | int | No | -1 | Maximum tokens to generate (-1 means unlimited for Ollama) |
| `max_retries` | int | No | 2 | Maximum raw LLM invocation retries on malformed output |
| `thinking_mode` | string | No | `"disabled"` | Ollama reasoning policy: `disabled`, `auto`, or `enabled` |

These defaults come from `broker.utils.llm_utils.LLMConfig` and
`LLMConfig.to_ollama_params`, merged by `resolve_ollama_params`. Per-agent
`llm_params` and CLI overrides can change the effective request. One
exception: when the working directory holds an `agent_types.yaml` whose
`global_config.llm` block leaves `num_predict` unset, the default becomes 2048
(`broker.utils.llm_utils._load_global_config`).

**Unused in the irrigation runner:** `global_config.water_system.*` is not
read by `examples.irrigation_abm.run_experiment`; it constructs
`WaterSystemConfig` from code and supported CLI arguments. Editing that YAML
block does not configure the water system. Reflection `triggers` and `method`
are read only by `ReflectionEngine.load_trigger_config`, which no runner calls; the two case runners
schedule their batch reflection with `reflection.interval` instead (`broker.run` reads
`triggers.decision_types` itself, see §2.1.3). Flood
`consolidation_threshold` is read when its memory engine is constructed.

**Example:**

```yaml
global_config:
  llm:
    temperature: 0.7
    num_ctx: 8192
    num_predict: 4096
    max_retries: 2
    thinking_mode: "disabled"
```

`thinking_mode` is capability-aware. When Ollama `/api/show` advertises
`thinking` and supplies no level metadata, `disabled` sends top-level
`think: false`, `enabled` sends `think: true`, and `auto` omits the field. The
same applies when the advertised levels include the requested boolean
(`false`/`true`, represented as booleans or strings). If a model advertises
thinking levels that do not include `false`, WAGF cannot enforce disabled mode: it omits
`think`, logs one warning for that model, and records `think_enforceable: false`
in the manifest. Unknown level metadata preserves the capability-based policy;
WAGF does not guess that a non-boolean level disables reasoning. Models with a
successful non-thinking capability response receive no `think` field.

If capability data is unknown, `disabled` sends `think: false` only for the
case-insensitive fallback families Gemma 4 (`gemma4`, `gemma-4`), Qwen 3 and
3.5, DeepSeek V3.1 and R1, Phi-4 Reasoning, GPT-OSS, and Magistral. Hugging
Face-style model names containing `gemma-4`, `gemma4`, or `qwen3` also match.
`enabled` and `auto` omit the field when support is unknown. Successful
capability responses are cached per Ollama endpoint and model, including a
successful response with no capability data, which is cached as unknown.
Connection errors, timeouts, and HTTP 5xx responses are not cached, so a later
call retries the lookup; each model emits at most one warning for these lookup
failures.

Only the strings `auto`, `disabled`, and `enabled` are valid. Invalid values
fail during configuration loading. Quote the value in YAML: YAML parses
unquoted `off` as the boolean `false`, which is invalid here.

Run manifests record the resolved mode and observed per-model field.
At each `run()` start, the runner refreshes its observation-sequence marker and
clears its run-owned request records. Each invocation records through that
run's capture context, so earlier and concurrent runs in the same process do
not leak observations into its manifest. For a local Ollama model with no
request observed for that run, `think_sent` and `think_value` are `null`;
`model_supports_thinking` reuses a cached capability when one exists and
otherwise reads `"unknown"`. Observed capability failures also record
`model_supports_thinking: "unknown"`.

The default changed from `auto` to `disabled`. Runs made before this change
that omitted the option used the model default, including thinking-on defaults
for Gemma 4 and Qwen 3. Select `auto` to reproduce that policy. For a
non-thinking model, this changes the manifest's mode but not the request body.
The former explicit `disabled` behavior sent `think: false` even to such a
model; the current request omits it, with equivalent model behavior.

For Qwen models, disabled mode also appends `/no_think` to the prompt. Enabled
mode does not append the suffix and preserves inline `<think>` tags. Ollama's
separate response `thinking` field is not currently retained in the audit.

Every Python entrypoint under `examples/` that exposes an LLM `--model`
option also accepts `--thinking-mode {auto,disabled,enabled}`. This includes
the irrigation, governed/single/multi-agent flood, reservoir,
catastrophe-model, and archetype-C runners. Deprecated wrappers pass
the option through to their canonical runner. Omitting the flag inherits the
framework setting.

#### 2.1.5 global_config.governance

Controls the governance validation loop -- how many times the broker retries
after a rule blocks a decision, and how many violation reports are included
per retry prompt.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `max_retries` | int | No | 3 | Maximum governance loop retries after rule violations |
| `max_reports_per_retry` | int | No | 3 | Maximum `InterventionReport` objects injected per retry |
| `shuffle_options` | bool | No | false | Randomize skill option order per LLM call (mitigates positional bias) |
| `stable_option_ids` | bool | No | false | Keeps each action's number when an option is taken off the menu, and accepts only an offered number as the decision. Cannot be combined with `shuffle_options`. See [Fixed option numbers](#fixed-option-numbers). |
| `domain` | string | No | (none) | Domain selector for domain-specific validator injection (e.g., `irrigation`) |
| `advise_mode` | string | No | `off` | Soft-rule channel: `off` / `record` / `feedback`. See below. |
| `rule_modes` | mapping | No | (absent) | `{rule id: mode}` with mode `off` / `told` / `checked` / `told_and_checked`. A rule not listed is `checked`. See [2.4.6](#246-rule-modes-told-checked-both-or-neither). |
| `intervention_framing` | string | No | `plain` | The only supported retry wording. Each report gives the rule’s reason in plain language. |
| `retry_feedback_mode` | string | No | `full` | Red-team objection 3 ablation on the BLOCKING retry loop: `full` / `placebo` / `silent`. See below. |
| `feasible_set_feedback` | bool | No | false | Ends every ERROR retry prompt with the actions that pass every rule this step |
| `appraisal_freeze` | bool | No | false | Within one decision, every rule reads each construct label (a key containing `_LABEL`) as the agent FIRST STATED it (the first parsed attempt's value, or the first later value if that attempt gave none), so a retry cannot pass a label rule by rewriting its label; the feasible-set line uses the same labels. Refused with `multi_skill.enabled` or the runner's cognitive cache. See `ARCHITECTURE.md`, "Appraisal freeze". |
| `hide_registry_backstop_reports` | bool | No | false | A retry prompt leaves out the registry backstop results (`precondition_violation`, `output_schema_violation`) of an attempt an identity rule already blocked; they stay in the audit |
| `summary_counts_python_checks` | bool | No | false | `governance_summary.json` also counts a blocking result that names its rule only by `rule_id` (a Python check), counted the same way `rules_hit` ids are, as the audit CSV's `failed_rules` already names it. Off, those blocks are left out of `total_interventions`, `rule_frequency`, `retry_exhausted` and `retry_success`. `scaffold_domain` turns it on |
| `summary_counts_per_decision` | bool | No | false | `governance_summary.json` counts each rule that blocked any attempt of a decision once for that decision (`rule_frequency`, `total_interventions`), and each such decision once as `retry_success` (a governance retry repaired it) or `retry_exhausted`. A rule that `governance.advise` turned into advice counts too, also when the advisory answer was approved without a retry, and under `multi_skill` the second action's rules count with the first action's, each rule once per decision. Off, a YAML rule counts once per blocked attempt plus once at the end, and `retry_success` counts rule ids. Warnings stay per attempt. `scaffold_domain` turns it on |
| `plain_action_names` | bool | No | false | Shows blocked skill ids in plain words in retry reports (`increase demand` instead of `increase_demand`); audit values keep the skill id |
| `rule_id_prefix` | bool | No | true | `false` drops the `[Rule: <id>] ` prefix from YAML identity/thinking rule messages (no rule id in retry prompts) |

**Example:**

```yaml
global_config:
  governance:
    max_retries: 3
    max_reports_per_retry: 3
    shuffle_options: true
```

**`advise_mode` (v0.8, PR-6)** gives WARNING-level rules a channel they did not
have. The governance retry loop comprehends only `v.errors`, and a WARNING
result carries an empty `errors` list by construction, so before this key a
WARNING rule could not reach the model at all — and the audit row recorded that
it fired without recording whether anything was done about it.

| Value | Extra LLM calls | Model told? | Columns added |
|---|---|---|---|
| `off` (default) | 0 | no | none — byte-identical to a pre-PR-6 run |
| `record` | 0 | no | the eleven soft-rule columns; `advise_shown` always `False` |
| `feedback` | at most 1 per decision | yes | the same eleven, with `advise_shown=True` on decisions where the advice was rendered |

The eleven are `soft_advise_mode`, `advise_findings`, `advise_shown`,
`advise_reports_shown`, `advise_skill_before`, `advise_skill_after`,
`advise_executed_stage`, `advise_parse_failed`,
`advise_post_validation_invalid`, `advise_post_validation_rules` and
`soft_findings_unidentified`. Full semantics: `docs/AUDIT_SCHEMA.md`.

Under `feedback` the proposal is **never blocked** by a soft rule. The single
advisory call is issued only when the proposal is otherwise APPROVED — with a
hard rule already blocking, the retry loop is about to re-prompt anyway — and if
the model's post-advice proposal would itself fail validation it is DISCARDED
rather than retried: the pre-advice proposal executes,
`advise_executed_stage` reads `pre`, and `advise_post_validation_invalid`
records what happened. An unknown value raises at config load rather than
reading as `off`, because a run with no soft-rule record and nothing saying the
channel was requested is exactly the silent-wrong-data failure this key exists
to avoid.

Not the same key as `governance.advise` (P0-1c), which *demotes* rules authored
as ERROR into advisories for an experiment arm. Read by
`AgentTypeConfig.get_governance_advise_mode()`. Full semantics:
`docs/guides/governance_layers.md`.

**`retry_feedback_mode` (red-team objection 3)** governs ONLY the BLOCKING
governance retry loop (`RetryMixin._governance_retry_loop`) — the loop that
fires after an ERROR-level rejection and re-prompts up to `max_retries`
times. It answers the objection that a measured governance effect could be
nothing more than "the model got another attempt", not "the model was told a
specific rule".

| Value | Validator decides WHEN a proposal is rejected | LLM-facing retry text |
|---|---|---|
| `full` (default) | same rules, same schedule, same `on_retry_exhausted` fallback | one plain line per report with the choice and the reason |
| `placebo` | identical | the adapter's wrapper-only rendering — header + closer + original prompt, no rules block at all (`format_intervention_prompt(..., include_reports=False)`) |
| `silent` | identical | the ORIGINAL prompt, byte-for-byte, on every retry attempt: no header, no closer, no rules block, no framing at all |

The placebo wrapper keeps the plain retry header and closer. In every mode
the audit CSV records `failed_rules` and `error_messages` from the original
validation results.

This is mechanically the **A'' wrapper-only control** already used by
`governance.advise`'s own `mode="wrapper"` for the advisory channel — NOT the
same mechanism as that channel's `mode="placebo"` (which keeps the same
report count/shape and replaces each report's text, for the separate,
NON-BLOCKING single advisory call). Same knob NAME (`placebo`), different
mechanism, different code path, no shared state.

`silent` goes further: `_governance_retry_loop` sets the retry prompt to
`prompt` (the unchanged original) directly, with no adapter call at all: no
header, no closer, no framing, nothing. It is a strictly more content-free
control than `placebo`, which still keeps the "your previous response was
not accepted" framing on purpose.

Read by `AgentTypeConfig.get_governance_retry_feedback_mode()`. An unknown
value raises at config load, and `_governance_retry_loop` raises again if it
ever sees an unrecognised value on the resolved attribute, a config/override
bug here must never silently run as `full` and leak rule content into a run
an operator believed was content-free. CLI: `examples/single_agent/run_flood.py
--retry-feedback-mode {full,placebo,silent}`. Full semantics:
`docs/guides/governance_layers.md`.

#### Fixed option numbers

By default the options are renumbered every time: when option 1 is taken off a
three-option menu, the other two are shown as 1 and 2, so the same number can mean
different actions in different years. With `stable_option_ids: true`:

- each action keeps its position in the agent type's `actions` list, so the menu
  above shows 2 and 3;
- the decision is the top-level decision field of the response's one JSON object,
  and it must be one of the numbers offered. Text may come before the object if it has no
  `{`. Any other response, broken JSON included, is rejected and the model is asked again.
  For a first answer the new prompt says what was wrong and which numbers are offered; for
  an answer to a rule's retry it is the usual format message. The parser does not look for
  a digit or an action name elsewhere in the response, as it does without this setting;
- the prompt template must contain `{options_text}` or `{skills_text}`;
- the built-in `mock` model picks the first option line of the menu.

---

#### 2.1.5b global_config.validators

Opt-in validator-behaviour flags. **Default OFF for byte-identity reasons.**

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `framework_aware_labels` | bool | No | false | Resolve construct labels against the agent type's own registered framework alphabet, and record `construct_missing` instead of assuming a middle value. See below. |

**`framework_aware_labels` (v0.8, PR-6)** fixes a genericity gap that stops at
enforcement. Framework *registration* is generic — a domain declares
`psychological_framework: financial` and the frameworks registry supplies
`AGGRESSIVE -> A`, `CONSERVATIVE -> C`. Enforcement was not:
`AgentValidator.get_label` normalised every label through a hardcoded
`VL / L / M / H / VH` alphabet and, on a miss, truncated to two characters, so
`AGGRESSIVE` became `"AG"`, matched nothing, and **every `financial` rule
silently never fired**. A rule that never fires and a rule that is never
violated leave the same audit trail, which is why this survived.

With the flag on:

- labels resolve against the framework's registered alphabet, on **both** sides
  of the comparison (a rule written `values: ["AGGRESSIVE"]` matches a model
  that answered `A`, and the reverse);
- the two-character truncation is gone;
- a construct the model did not report makes its rules **not fire** and records
  a `construct_missing` WARNING finding — never a fabricated middle value. This
  reconciles three formerly divergent behaviours (see
  `docs/guides/governance_layers.md` §3).

A five-level domain behaves identically either way. Default OFF because the
truncation defect is load bearing for the frozen corpora. Read by
`AgentTypeConfig.get_validators_framework_aware_labels()`.

```yaml
global_config:
  validators:
    framework_aware_labels: true
```

---

#### 2.1.6 global_config.audit

Opt-in audit columns. Every field here is **default OFF for byte-identity
reasons**: the CSV's fieldnames are derived from the trace's row keys, so a
flag that is off emits no key, adds no column, and leaves a rerun of a
published corpus byte-identical. Turn them on for all NEW runs.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `corrected_status_columns` | bool | No | false | Report what the broker DID rather than what it approved. See below. |
| `executed_skill_columns` | bool | No | false | Adds `executed_skill` + `executed_via_fallback`. Implied by `corrected_status_columns`. |
| `initial_proposal_columns` | bool | No | false | Adds `initial_skill`, `initial_labels`, `attempt_skills` — the FIRST proposal, before the retry loop overwrote it |
| `advise_columns` | bool | No | false | Adds the advisory-arm payload plus a per-decision `llm_calls` count |
| `param_columns` | bool | No | false | Adds one `proposed_param_<name>` column per multi-field setpoint |
| `grounding_columns` | bool | No | false | Forces `rules_world_grounded` + `rules_self_report` on. Already ON automatically whenever the active profile declares a world-grounded rule, so set this only to get the columns in a self-report-only profile. |
| `decider_columns` | bool | No | false | Forces `decider` + `decider_path` on. Already ON automatically whenever any agent type declares a `decider:` other than `llm` (see §2.3.5), so set this only to record provenance in an all-`llm` run. |
| `attempt_columns` | bool | No | false | Adds `attempt_labels`, `attempt_failed_rules` (per attempt, in step with `attempt_skills`) and `appraisal_relabeled`. Refused with an advisory channel on. |
| `attempt_magnitude_columns` | bool | No | false | Adds `initial_magnitude` (the first attempt's number) and `attempt_magnitudes` (each attempt's number, in step with `attempt_skills`). Refused with an advisory channel on. `scaffold_domain --magnitude` turns it on |
| `retry_prompt_columns` | bool | No | false | Adds `retry_prompts`: the EXACT text sent on each governance retry attempt (one entry per retry, `[]` for a decision that never retried), under whichever `retry_feedback_mode` is active (full/placebo/silent each record what was actually sent). JSONL-only -- `trace_to_csv_row` does not know this key, so it never adds a CSV column. |
| `state_columns` | list of strings | No | (none) | One `state_<key>` column per listed key of the decision's agent state; a missing key is written `unobserved` |

**`corrected_status_columns` (v0.7)** is the one to set if you are starting a
new study. Without it the audit CSV reports the BLOCKED proposal as if it were
the outcome, and reports placeholders as if they were observations. With it:

- **new column `execution_path`** — `approved` / `rejected_default` /
  `rejected_proposal` / `no_worse_than_default` / `fallback` / `aborted` /
  `not_executed`, naming which
  branch produced `executed_skill`. Only on `rejected_default` does
  `final_skill` name an action that never happened.
- **`executed_skill` + `executed_via_fallback`** — as for
  `executed_skill_columns`; you do not need to set both flags.
- **`fallback_activated`** changes meaning: derived from what EXECUTED, so a
  plain-`REJECTED` row on which the registry default ran now reads `True`
  instead of `False`.
- **`rules_personal_hit` / `_social_` / `_thinking_` / `_semantic_`** stop
  being structurally zero: the category is INFERRED from the validator's
  `tier` / name / rule id when it sets no explicit `category` (the production
  `AgentValidator` never sets one). Inferred, not declared — only categories a
  producer's tier labels can express populate, and rules whose category cannot
  be named (identity and other precondition rules) are reported as
  `rules_uncategorised_total` / `rules_uncategorised_ids` in
  `run_integrity.json` rather than filed under a plausible bucket.
- **`mem_top_emotion` / `mem_top_source`** read `unobserved` when the memory
  records carry no such key, instead of the `neutral` / `personal` literals
  that look exactly like a real unanimous value.
- **one extra row per aborted step** — a step whose output never parsed gets
  an `ABORTED` sentinel row, so per-agent-year row counts stay comparable
  between arms instead of shrinking on the arm with more parse failures.

If you skip it, a corpus produced today carries all five defects and the
analyst must apply the known-limitation table in `docs/AUDIT_SCHEMA.md`.

**Example:**

```yaml
global_config:
  audit:
    corrected_status_columns: true   # executed truth + execution_path
    initial_proposal_columns: true   # what the agent proposed FIRST
```

Read by `AgentTypeConfig.get_audit_corrected_status_columns()` and its four
siblings (`broker/utils/agent_config.py`). A malformed `audit:` block (a
scalar rather than a mapping) reads as all-off and never raises. Full column
semantics and the deterministic remap rule: `docs/AUDIT_SCHEMA.md`,
"Corrected status columns".

---

#### 2.1.7 global_config.parsing

Opt-in parsing hardening for `UnifiedAdapter`
(`broker/utils/parsing/unified_adapter.py`). **Default OFF for byte-identity
reasons**: the flag changes `parse_layer` / `parse_confidence` /
`parsing_warnings` values and the JSONL-only `decision_source` field on rows
that would otherwise be digit-inferred, so a published corpus must reproduce
byte-identically with it absent.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `strict_layers` | bool | No | false | Disable every digit route that is not scoped to a decision line, fix two dormant parser bugs, and stop mislabeling parser-substituted defaults as reasoned decisions. See below. |

**`strict_layers` (v0.8, PR-4)** closes an audit-discovered gap in the parser's
last-resort layers. Without it:

- A stray digit **anywhere** in the model's free text — even inside an
  unrelated JSON field like `"confidence": 3`, or in "3 of my neighbours
  moved" — can become the decision. This is completely ungated by the
  per-agent-type `parsing.strict_mode` YAML key (that flag gates only a
  *different*, later bracket-number layer, and even there it is bypassed on
  every retry). In real-model runs a visible share of rows can be
  decided this way.
- Those digit-inferred rows are stamped `parse_confidence=0.95` — the
  schema's highest tier, meant for a clean JSON parse — whenever the raw text
  also happened to contain (unusable) JSON, because the confidence check
  tests `"json" in parse_layer` before `"digit"`.
- A non-strict adapter fallback that returns the domain default
  (`parse_layer == "default"`) and then happens to pass governance is
  recorded as `decision_source == "llm_reasoned"` in the JSONL trace — the
  model never made a decision; the parser substituted one.

With `strict_layers: true`, the parser's fallback chain behaves as follows.
"Fires" means the route can decide the row.

| # | Route | ON behaviour |
|---|---|---|
| 1 | Enclosure extraction (`<<<DECISION_START>>>` …) | unchanged |
| 2 | JSON `decision` / `choice` / `action` key resolution | unchanged — this is the contract |
| 3 | `json_plus_digit` recovery after the JSON block | **disabled** (its keyword prefix is optional, so it matches any trailing digit) + warning |
| 4 | JSON-decode exception | unchanged control flow, now records a `parsing_warnings` entry instead of `pass` |
| 5 | Keyword decision-line digit (`Decision: 3`) | **fires**, re-anchored so the digit must BE the value (see below); `parse_layer` `keyword+digit` at `parse_confidence` **0.50** (down from 0.70 flag-OFF) |
| 6 | Keyword choice phrase (`I choose 3`, `choice 3`) | **fires** (explicit choice phrase); `parse_layer` `keyword+digit` at `parse_confidence` **0.50** (down from 0.70 flag-OFF) |
| 7 | Keyword skill-name recovery (step 2b, dead flag-OFF) | **fires**, scoped to the decision line only; own `parse_layer` `fuzzy_name` at confidence 0.50 + warning |
| 8 | Naked digit anywhere in the text | **disabled** + warning |
| 9 | Bracket/digit LAST RESORT (`[3]`, last digit) | **disabled** in BOTH arms — the `strict_mode: false` arm and the `retry_attempt > 0` arm — + warning |
| 10 | Domain default (`parsing.default_skill`) | unchanged; reached by `strict_mode: false` rows |
| 11 | `return None` → retry | unchanged; the warnings collected on the failed attempt are no longer discarded (see below) |

Routes 5 and 6 survive on purpose: `Decision: 3` is what the prompt asks the
model for, so a digit there is the answer, not a guess. They are relabelled
`keyword+digit` (from a flat `keyword`) so `parse_layer_digit_share` still
counts them — "the digit routes are closed" is true only of the routes that
are, and the counter has to keep saying so. Surviving is not free, though:
under the flag both routes are re-priced to the digit tier,
`parse_confidence` **0.50**, down from the `keyword` tier's 0.70 flag-OFF —
`"digit" in parse_layer` now outranks the plain keyword check, so a
decision-line digit is never awarded a keyword parse's confidence again.

Route 5's anchor is the single constant `DECISION_VALUE_DIGIT_RE` in
`broker/utils/parsing/unified_adapter.py` — read it there rather than trusting
a copy here, and note that the layer sees text AFTER the preprocessor. The
requirement is that the digit be the decision VALUE, not merely somewhere on
the decision line: `Decision: 3`, `"decision": 3`, `{'decision': 3,`,
`Decision: [3]`, `Decision: (3)` and `my decision is 3` all resolve, while
`Decision: I will revisit this in 2 or three years` and `Decision: relocate
within 3 years` do not. A digit the pre-flag search would have taken and the
anchor rejects is itself recorded as a `parsing_warnings` entry, so an
over-tight anchor shows up in the audit rather than as an unexplained rise in
`default` rows.

Also under the flag:

- `parse_confidence` checks `"digit" in parse_layer` first, so any
  digit-recovered row is stamped at the digit tier (0.50) regardless of
  whether unusable JSON was also present.
- Each disabled route appends one `parsing_warnings` entry naming what it
  suppressed (`STRICT_LAYERS: suppressed candidate digit 3 -> relocate
  (naked-digit layer)`), and only when a digit would genuinely have been
  taken.
- Warnings collected on an attempt that returns `None` are handed to the next
  attempt's proposal, or to the `ABORTED` sentinel row — flag-OFF they die
  with the discarded proposal, so the one row that records a parse failure
  says nothing about why.
- `decision_source` reports the new value `"default_substituted"` instead of
  `"llm_reasoned"` for an APPROVED proposal whose `parse_layer` is/contains
  `"default"`.

**What a suppressed row becomes depends on the per-agent-type
`parsing.strict_mode`**, and the two regimes are not alike:

| `parsing.strict_mode` | What happens to a row whose only candidate was a suppressed digit |
|---|---|
| `true` (default) | Route 11: `parse_output` returns `None` → format retry. If the retries also fail, the step ends `REJECTED_FALLBACK`, or as an `ABORTED` sentinel row under `audit.corrected_status_columns`. **`decision_source == "default_substituted"` cannot occur** — there is no proposal to substitute a default into. |
| `false` | Route 10: the row takes `parsing.default_skill` with `parse_layer == "default"`, carries the suppression warning, and is the row the new `default_substituted` classification labels. |

**Enable this together with `audit.corrected_status_columns`.** Without it, a
`strict_mode: true` step that now aborts rather than guessing writes no audit
row at all, so hardening the parser would shrink the denominator of whichever
arm the model struggled with more — trading a wrong number for a missing one.

**Example:**

```yaml
global_config:
  parsing:
    strict_layers: true
  audit:
    corrected_status_columns: true   # strongly recommended alongside
```

Read by `AgentTypeConfig.get_parsing_strict_layers()`
(`broker/utils/agent_config.py`), resolved once per parse call through
`resolve_strict_layers_flag`
(`broker/utils/parsing/unified_adapter.py`), which coerces to a real `bool`
and warns once per process on a getter that raises or returns a non-bool. A
malformed `parsing:` block (a scalar rather than a mapping) reads as off and
never raises. `strict_layers` is read from `global_config.parsing` **only** —
under a per-agent-type `parsing:` block it is silently ignored, which
`broker.tools.validate_prompt` warns about. Full column semantics, the
readiness-report `parse_layer_digit_share` / `parse_layer_default_share`
counters, and the `decision_source` enum: `docs/AUDIT_SCHEMA.md`.

---

#### 2.1.8 global_config.coupling

Two independent flags share this block; both default OFF when the key is
absent from a config's `global_config.coupling` block. The irrigation
example config (`examples/irrigation_abm/config/agent_types.yaml`) ships
`context_contract: true` explicitly (2026-09-25); the framework-wide
default below is what a domain gets when it does not set the key at all,
not a statement about what the example configs set.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enable` | bool | No | (pack default) | Two-layer environment-coupling flag: wraps `sim_engine` in `EnvironmentCouplingAdapter`. See `broker/coupling/flag.py` and `docs/COUPLING_CONNECTORS.md`. Not further documented here — this section's new addition is `context_contract` below. |
| `context_contract` | bool | No | false (irrigation example config: true) | Opt-in fail-loud guard on a domain environment's per-agent `get_agent_context()` handoff (PR-9, F1). Irrigation is the first consumer. See below. |

**`context_contract` (PR-9, F1 remediation).** `IrrigationEnvironment
.get_agent_context()` — the ONLY place per-agent physical state (Lake
Mead level, precipitation, water right, curtailment, drought index, and
ten more fields) crosses into the LLM prompt — reads every field with a
silent `.get(key, 0)` / `.get(key, False)` / `.get(key, "unknown")`
default. A genuinely missing value is therefore indistinguishable from a
real zero. With this flag `true`, every field is checked against a
`CouplingContract` (`examples/irrigation_abm/irrigation_coupling.py`)
BEFORE any default is applied: a field that is actually absent raises
`CouplingViolation` naming it; a field that is present is returned
UNCHANGED (the guard adds a fail-loud floor, it never rewrites a value).

**Exactly what the flag enforces, and what it does not.** The coupling
layer advertises four numerical-correctness checks; this path runs two of
them, so a write-up must not credit all four:

- At contract CONSTRUCTION: direction (every observation is
  `world_to_agent`) and double-count (one `consumer_of_record` per
  quantity), via `CouplingContract.__post_init__`; plus unit-declared and
  `lo <= hi`, via `VarSpec.__post_init__`.
- At RUNTIME under the flag, per field per call: presence, then — for a
  present value — finite (no NaN/±inf), inside `[lo, hi]`, and of the
  declared dtype. Ten fields are numeric (`presence+range`); five are
  bool/str and have no range to check (`presence+type`).
- NOT run on this path: `check_units()` and `check_cadence()` are never
  called, and NO unit conversion is verified. A value in the wrong unit
  that still falls inside the declared range passes.

The per-field breakdown is written into `run_integrity.json` as
`coupling_contract_fields` (a field → check-kind mapping) so a reader does
not have to reconstruct it.

**All three irrigation runners read this flag** — `run_experiment.py`,
`run_ungoverned_experiment.py` and `run_fql_baseline.py` — through the same
`AgentTypeConfig` getter, so the governed and no-validator arms of a
comparison are guarded or unguarded together.

Two fields (`precipitation`, `lake_mead_level`) are basin-scoped by the
underlying environment's own design (Upper Basin agents get a
precipitation signal, Lower Basin agents get a Lake Mead elevation signal
— see `_BASIN_SCOPED_FIELDS` in `irrigation_coupling.py`) and are only
checked for the basin they apply to; the guard does not require every
agent to carry both.

**Example:**

```yaml
global_config:
  coupling:
    context_contract: true
```

**OPT-IN, default-OFF by byte-identity necessity**: this changes nothing
about the returned context on a fully-populated run (verified: the v21
5-agent / 4-year synthetic mock run raises no `CouplingViolation` with
the flag on), but a config that DOES have missing physical state now
fails the run instead of silently prompting the LLM with a fabricated
zero — so every published irrigation corpus must reproduce with the flag
absent, and a NEW run should enable it.

Read by `AgentTypeConfig.get_coupling_context_contract()`
(`broker/utils/agent_config.py`), consumed by
`IrrigationEnvironment.__init__(coupling_contract_active=...)` in all three
irrigation runners. Active/inactive status, the per-field check mapping, the
uncovered context keys, and the number of guard calls that actually ran are
recorded unconditionally in `run_integrity.json` as
`coupling_contract_active` / `coupling_contract_fields` /
`coupling_contract_uncovered_keys` / `coupling_guard_calls` — a side
artifact, never the audit CSV. Full schema: `docs/AUDIT_SCHEMA.md`.

---

### 2.2 shared

Shared definitions referenced across all agent types. These are accessed
via `AgentTypeConfig.get_shared(key)`.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `rating_scale` | string | Yes | -- | Rating scale definition injected into prompts (e.g., VL/L/M/H/VH) |
| `criteria_definitions` | string | No | "" | Prose definitions of behavioral constructs (e.g., PMT constructs) |
| `response_format` | object | Yes | -- | Structured output format the LLM must follow (see below) |
| `constructs` | object | No | {} | Shared construct extraction definitions |

#### 2.2.1 shared.response_format

Defines the structured output delimiters and fields the LLM must produce.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `delimiter_start` | string | Yes | -- | Start marker for structured response block (e.g., `<<<DECISION_START>>>`) |
| `delimiter_end` | string | Yes | -- | End marker for structured response block (e.g., `<<<DECISION_END>>>`) |
| `fields` | list[object] | Yes | -- | Ordered list of expected response fields (see below) |

**Response field sub-fields** (`shared.response_format.fields[]`):

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `key` | string | Yes | -- | Field name in parsed output dictionary |
| `type` | string | Yes | -- | Field type. Valid values: `appraisal`, `choice`, `text`, `numeric`, `secondary_choice` |
| `required` | bool | Yes | -- | Whether the field must be present for a valid parse |
| `construct` | string | No | -- | Construct label key this field maps to (e.g., `TP_LABEL`). Required when `type: appraisal` |
| `reason_hint` | string | No | -- | Hint text shown to the LLM explaining what this appraisal captures |
| `description` | string | No | -- | Human-readable description of the field |
| `min` | number | No | -- | Minimum value (for `type: numeric`) |
| `max` | number | No | -- | Maximum value (for `type: numeric`) |
| `unit` | string | No | -- | Unit label (for `type: numeric`) |

The agent's action number in a new case is a numeric field named `magnitude` with `min: 0` and `max: 1`; `validate_prompt` warns when a field of that name allows more than 1, and `broker.run --strict-keys` refuses it. See "The action number" in `docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md`.

**Example:**

```yaml
shared:
  rating_scale: |
    ### RATING SCALE:
    VL = Very Low | L = Low | M = Medium | H = High | VH = Very High

  response_format:
    delimiter_start: "<<<DECISION_START>>>"
    delimiter_end: "<<<DECISION_END>>>"
    fields:
      - { key: "threat_appraisal", type: "appraisal", required: true,
          construct: "TP_LABEL", reason_hint: "How threatened do you feel?" }
      - { key: "coping_appraisal", type: "appraisal", required: true,
          construct: "CP_LABEL", reason_hint: "How well can you cope?" }
      - { key: "decision", type: "choice", required: true }
```

---

### 2.3 Agent Type Blocks

Each agent type is a top-level key (e.g., `household_owner`, `irrigation_farmer`,
`nj_government`). The `AgentTypeConfig.get(agent_type)` method returns the
corresponding dictionary.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `description` | string | No | "" | Human-readable description of this agent type |
| `prompt_template` | string | No | -- | Inline Jinja2/f-string prompt template. Mutually exclusive with `prompt_template_file` |
| `prompt_template_file` | string | No | -- | Path to external prompt file, relative to the folder of this YAML file. `python -m broker.run` refuses a file it cannot find there, and refuses `prompt_template` and `prompt_template_file` set together. |
| `llm_params` | object | No | {} | Per-type LLM overrides (same fields as `global_config.llm`) |
| `response_format` | object | No | (shared) | Per-type response format override (same schema as `shared.response_format`) |
| `multi_skill` | object | No | {enabled: false} | Multi-skill configuration (see below) |
| `parsing` | object | No | {} | LLM output parsing configuration (see below) |
| `log_fields` | list[string] | No | [] | Construct field names to log per decision |
| `memory` | object | No | {} | Per-type memory settings. `retrieval_top_k` (default 3) is how many memories go in the prompt in runners built on `ExperimentBuilder`, `broker.run` included, with the window engine (the humancentric engine in legacy ranking uses `window_size` and `top_k_significant` instead, §2.1.1). `ExperimentBuilder` uses this block, or the `default` block's `memory` when this one is empty; it does not fall back to `global_config.memory`. `ExperimentBuilder.build` replaces each agent's `memory_config` with this block (whenever `with_governance` gave it a config path), so a `memory_config` set on an agent object before `build` is lost. `rejection_line_style` accepts only `executed`, the default for every runner. The line names the action that ran and any executed magnitude (Invariant 7 in `broker/INVARIANTS.md`). |
| `feedback` | object | No | {} | Feedback dashboard configuration |
| `actions` | list[object] | No | [] | Action definitions (legacy path -- may also be under `parsing.actions`) |
| `governance` | object | No | {} | Inline governance profile (for agent types that nest rules inside their block) |
| `decider` | string \| object | No | `llm` | WHO decides for this agent type (see §2.3.5) |

#### 2.3.1 multi_skill

Enables agents to propose a primary and secondary skill in a single turn.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `enabled` | bool | No | false | Enable multi-skill proposals |
| `max_skills` | int | No | 2 | Maximum skills per turn. Current implementation is capped at 2 (primary + optional secondary). |
| `execution_order` | string | No | `"sequential"` | Execution strategy. Current supported value is `sequential`. |
| `secondary_field` | string | No | `"secondary_decision"` | Response field key for the secondary skill |
| `secondary_magnitude_field` | string | No | -- | Response field key for secondary magnitude |
| `conflicts` | object | No | {} | Per-skill conflict map: `{skill_A: [skill_B, ...]}` |

**Example:**

```yaml
household_owner:
  multi_skill:
    enabled: true
    max_skills: 2
    execution_order: sequential
    secondary_field: secondary_decision
    conflicts:
      elevate_house: [buyout_program]
      buyout_program: [elevate_house, buy_insurance]
```

#### 2.3.2 parsing

Controls how the broker extracts structured decisions from raw LLM output.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `decision_keywords` | list[string] | No | ["decision"] | JSON keys to search for the decision value |
| `default_skill` | string | No | -- | Adapter fallback in non-strict parsing; a first answer that remains unparseable after format retries is ABORTED and executes nothing |
| `global_skills` | list[string] | No | [] | Skills that are always available regardless of preconditions |
| `full_disclosure` | bool | No | false | Bypass relevance retrieval: present ALL *eligible* skills un-truncated (NOT "all available" — preconditions still apply). Set `true` for agents whose actions are mutually-exclusive strategic choices; otherwise `SkillRetriever` truncates the menu to `top_n` by relevance and silently drops low-relevance options (the Phase 6T-F influencer menu-collapse bug) |
| `strict_mode` | bool | No | false | Reject any output that does not match a known skill ID or alias |
| `preprocessor` | object | No | {} | Output preprocessor config (see below) |
| `proximity_window` | int | No | 35 | Character window for proximity-based construct extraction |
| `list_delimiters` | list[string] | No | [] | Additional delimiters for list-format parsing |
| `actions` | list[object] | No | [] | Action definitions with aliases (see below) |
| `constructs` | object | No | {} | Construct extraction rules (see below) |
| `skill_map` | object | No | {} | Maps numeric/shorthand keys to canonical skill IDs |
| `synonyms` | object | No | {} | Maps construct synonyms for fuzzy matching |
| `audit_keywords` | list[string] | No | [] | Domain keywords for hallucination audit |
| `audit_context_fields` | list[string] | No | [] | State fields to include in audit context |
| `audit_blacklist` | list[string] | No | [] | Words excluded from hallucination scoring |
| `audit_stopwords` | list[string] | No | [] | Common domain words excluded from audit term frequency |

**Preprocessor sub-fields** (`parsing.preprocessor`):

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `type` | string | Yes | -- | Preprocessor type. Valid values: `smart_repair` |
| `quote_values` | list[string] | No | [] | Values to auto-quote during repair (e.g., `["VL", "L", "M", "H", "VH"]`) |

#### 2.3.3 parsing.actions

Each action maps a canonical skill ID to human-readable aliases and a
description. The parser uses these to resolve LLM output to valid skill IDs.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `id` | string | Yes | -- | Canonical skill ID (must match a skill in `skill_registry.yaml`) |
| `aliases` | list[string] | No | [] | Alternative names/abbreviations the LLM might produce |
| `description` | string | No | "" | Human-readable description shown in prompts |
| `requires` | object | No | {} | Per-action precondition overrides |

**Example:**

```yaml
parsing:
  actions:
    - id: do_nothing
      aliases: [DN, nothing, wait, "Do nothing"]
      description: Take no action this year
    - id: buy_insurance
      aliases: [FI, insurance, "Buy insurance"]
      description: Purchase NFIP flood insurance
```

#### 2.3.4 parsing.constructs

Defines extraction rules for behavioral constructs from LLM output. Each key
is a construct name (e.g., `TP_LABEL`, `WSA_LABEL`).

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `keywords` | list[string] | Yes | -- | Context keywords that indicate proximity to this construct |
| `regex` | string | Yes | -- | Regular expression to extract the construct value |

**Example:**

```yaml
parsing:
  constructs:
    TP_LABEL:
      keywords: [threat, severity, vulnerability]
      regex: '(?i)(?:label)?[:\s\*\[]*\b(VL|L|M|H|VH)\b'
    TP_REASON:
      keywords: [threat, severity, vulnerability]
      regex: '(?i)(?:reason|why|because|explanation)[:\s\*]*(.*)'
```

#### 2.3.5 decider

**`decider` (v0.9, PR-8)** names WHO decides for this agent type. Absent means
`llm`, which is what every config written before v0.9 means — and the resolved
callable is then the identical object `ExperimentRunner.get_llm_invoke` returns,
so adding this key to the schema changed nothing for a config that does not use
it.

Two forms:

```yaml
household_owner:
  decider: llm                 # a bare registered name

household_renter:
  decider:                     # or a {name, params} mapping
    name: rule_based
    params:
      default_action: do_nothing
      reasoning: {TP_LABEL: M, CP_LABEL: M}
      rules:
        - id: repeat_loss_relocate
          action: relocate
          when:
            flood_zone: {not_in: [LOW]}
            flood_count: {gte: 2}
          reasoning: {TP_LABEL: VH, CP_LABEL: L}
```

| Name | Decides how | Params |
|------|-------------|--------|
| `llm` | the agent type's language model — the default | -- |
| `rule_based` | a rule table, top to bottom, first match wins | `rules`, `default_action` (**required**), `reasoning` |
| `hybrid` | the rule table first; the model answers what no rule matched | `rules`, `reasoning` (`default_action` is **refused**) |
| `parametric` | a decision object the domain supplies | `target` (`module.path:Attr`), `init`, `method`, `fields` |

Domains register deciders of their own through the `DomainPack` hook
`decider_factories()`; those names are then usable here exactly like a built-in.

**Rule tables.** Each rule is `{id, action, when, reasoning}`. `when` maps a
field name to a literal, a list (membership), or an operator mapping using
`eq` / `ne` / `gt` / `gte` / `lt` / `lte` / `in` / `not_in`. Every condition
must hold. Field names resolve against `agent_id` / `agent_type` first, then
this period's environment dict, then the agent — its `custom_attributes`,
`fixed_attributes` and `dynamic_state`, its raw state params and its plain
attributes. So `agent_id: {in: [...]}` expresses a literal subset of the
population without the domain inventing a marker attribute. A field nothing in
scope carries never matches; absence is not satisfaction, and each such field
is logged once and counted into `run_integrity.json` → `rule_field_unresolved`,
because a permanently-false condition otherwise reads exactly like one that was
evaluated and did not match.

**`scope:` (per field).** A condition mapping may carry `scope:` alongside its
operators — `{gte: 1.2, scope: env}`. It is not an operator; it names which
plane the field is read from, and is stripped before the condition is
evaluated. `auto` (the default) reads the environment then the agent; `env`
reads the environment only; `agent` reads the agent only. Write `env` when the
rule is about a world variable the agent also keeps a copy of: the agent's copy
is typically refreshed at the END of the period, so `auto` would answer with
last period's number while the environment publishes this one. An unrecognised
scope raises when the table is built rather than being coerced, which is the
opposite of the world-variable `scope:` in §2.4 and deliberately so — a rule
table is built once at run start, so raising costs nothing and coercing would
read a plane the config did not name.

**`reasoning` is a declaration, not a self-report.** The labels a rule reports
are the appraisals its author says the rule encodes — the way a behavioural rule
is specified in a conventional ABM — and declaring them is what lets the same
governance rules evaluate this agent type and the model-driven ones. Omit them
and the rules reading those constructs simply do not fire on these rows, which
is recorded rather than assumed. The audit `decider` column is what tells a
reader which kind of label they are looking at.

**Failure behaviour.** An unregistered name is refused at BOTH ends —
`validate_prompt` reports a BLOCKER before the batch, and every declared
non-default decider is BUILT once at run start, before the first row, so an
unregistered name, a missing `default_action`, an unimportable `parametric`
target or an unknown `scope:` stops the run there with a traceback naming the
agent type. Nothing falls back to `llm`: a silent fallback would produce an
all-LLM corpus from a mixed-population config with nothing in the artifacts
saying so. Writing `decider:` under `global_config`, `shared:` or any other
non-agent top-level block is read by nothing at all, does not switch the audit
columns on, and is warned about for the same reason.

A rule's `reasoning` must report either NOTHING or every `*_LABEL` in this
agent type's `parsing.constructs`. A PARTIAL report makes the retry loop ask
for the missing ones; a rule table answers the retry identically, so every row
that rule produces exhausts its retries and lands ABORTED. `validate_prompt`
reports a partial report as a BLOCKER.

`llm` takes no `params:` and is refused if given any — it resolves to the agent
type's own callable and reads none of them, so params there are dead config
that also make "is this the default?" ambiguous. Configure the model under
`llm_params:`.

Declaring any non-`llm` decider turns on the `decider` / `decider_path` audit
columns for the whole run (§2.1.6). Full guide, including how the LLM statistic
columns read on a row no model produced:
`docs/guides/mixed_populations.md`.

---

### 2.4 Governance Rules

Governance rules enforce behavioral coherence and physical constraints on
agent decisions. Rules are organized into **profiles** (typically `strict`,
`relaxed`, `disabled`) and then by **agent type**.

The governance section can appear in two locations:

1. **Top-level `governance:` key** -- Preferred for multi-agent configurations.
   Keyed by profile, then agent type.
2. **Nested under an agent type block** as `<agent_type>.governance.profile.rules` --
   Allowed for single-agent configurations.

Each profile contains two rule lists per agent type:

- **`thinking_rules`** -- Behavioral construct checks (PMT appraisals, cognitive-appraisal coherence)
- **`identity_rules`** -- Physical state precondition checks (irreversible actions, caps)

#### 2.4.1 Top-Level Governance Structure

```yaml
governance:
  strict:                    # Profile name
    household_owner:         # Agent type
      identity_rules: [...]
      thinking_rules: [...]
    household_renter:
      identity_rules: [...]
      thinking_rules: [...]
  relaxed:
    household_owner:
      identity_rules: [...]
      thinking_rules: [...]
  disabled:
    household_owner:
      identity_rules: []
      thinking_rules: []
```

The profile is chosen per run by the `GOVERNANCE_PROFILE` environment variable,
which `ExperimentBuilder.with_governance()` sets from the runner's
`--governance-mode`. A profile name the config does not declare falls back to
`default` **silently** unless `global_config.governance.require_profile: true`
is set — turn it on for any sweep, or a typo'd arm name runs the wrong rule set
and the run still looks healthy.

**`grounded_v1`** (v0.8, PR-6) ships for the flood reference domain (the
irrigation one was retired with its pre-v3 rule set, WP3 2026-09-29). It
repeats the `strict` rules verbatim and adds one world-grounded ERROR rule, so a
`strict`-versus-`grounded_v1` comparison isolates that one rule. Select it with
`--governance-mode grounded_v1`. See `docs/guides/governance_layers.md`.

A thinking rule may carry an optional `suggestion:` string in its validation metadata. The plain retry prompt displays the rule message.

#### 2.4.2 thinking_rules

Thinking rules check LLM-reported behavioral construct labels (appraisals)
and block skill proposals that are incoherent with the agent's stated reasoning.

There are two syntax variants:

**Modern syntax (multi-condition):**

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `id` | string | Yes | -- | Unique rule identifier |
| `conditions` | list[object] | Yes | -- | List of conditions that must ALL be true to trigger the rule |
| `blocked_skills` | list[string] | Yes | -- | Skill IDs blocked when the rule triggers |
| `level` | string | No | `"ERROR"` | Enforcement level. Valid values: `ERROR` (block + retry), `WARNING` (log only) |
| `message` | string | No | "" | Human-readable explanation included in `InterventionReport` |
| `tell` | string | Only when told | -- | The sentence that states this rule in the prompt, used when its [mode](#246-rule-modes-told-checked-both-or-neither) is `told` or `told_and_checked`. |
| `grounding` | string | No | (inferred) | `world` or `self_report`. Override the inference. See "Grounding" below. |
| `exception_precondition` | string | No | -- | Agent-state flag that bypasses the rule only when its value is the boolean `true`; otherwise a matching rule blocks. The domain decides what the excepted action does. |

**Condition sub-fields** (`thinking_rules[].conditions[]`) -- a condition reads
EITHER a construct label the model emitted, OR a world variable it cannot author:

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `construct` | string | one of | -- | Construct label key (e.g., `TP_LABEL`, `WSA_LABEL`). Self-report. |
| `variable` | string | one of | -- | World-state variable name published by the environment or the agent's state tier. |
| `scope` | string | No | `auto` | Where to look up `variable`: `env`, `state`, `social`, `context`, or `auto` (env, then agent state, then the flattened context). Any other value is coerced to `auto` with a warning, and `validate_prompt` rejects it. |
| `values` | list | with `in` / `not_in` | -- | Values that satisfy this condition (e.g., `["H", "VH"]`) |
| `value` | scalar | with a comparison | -- | Right-hand side for `==`, `!=`, `<`, `>`, `<=`, `>=` |
| `operator` | string | No | `in` for a construct, `==` for a variable | `in`, `not_in`, `==`, `!=`, `<`, `>`, `<=`, `>=`, `is_true`, `is_false` |

`is_true` / `is_false` test IDENTITY against Python's `True` / `False`, not
truthiness: `1.0`, `"true"` and a numpy boolean all fail them. That is
deliberate — `1.0 == True` is true in Python, so an `==`-based flag test would
start matching a magnitude that happens to equal 1, and the audit row would show
the rule firing with nothing in it to explain why. Publish a real `bool` from
the environment adapter, or write `operator: "==", value: true`, which coerces.

All conditions are evaluated with AND logic -- every condition must match for the
rule to fire.

**Grounding.** A rule is `world` when at least one condition reads a `variable`
(or uses the `expression` / `precondition` / `social` dataclass shape), and
`self_report` otherwise; an explicit `grounding:` key wins. An `identity_rules`
entry's top-level `precondition:` also counts as world — those test simulator
state the model cannot author. Only a world-grounded rule can catch a decision
the *world* contradicts; a rule conditioned only on labels the model just wrote
checks one JSON object against itself. The audit row splits the rules that fired
into `rules_world_grounded` and `rules_self_report` accordingly. See
`docs/guides/governance_layers.md`.

A rule whose `variable` the environment did not publish does **not** fire, and
records a `world_variable_missing` WARNING naming the rule and the variable, so
"the world had nothing to object to" and "the rule could not read the world" are
different rows. When that is true of every grounded rule on every row,
`run_integrity.json` flags the run.

**Always write `scope:` on a world condition.** The broker builds its validation
context as `{"env_state": env, **agent_state, **env}`, so a name carried by both
planes resolves to the env copy and the agent's own value is unreachable.
A variable that cannot be read makes the rule **not fire** — the safe direction:
blocking an action on evidence nobody has is worse than missing a violation.

**Example (world-grounded):**

```yaml
- id: observed_event_low_appraisal_inaction
  grounding: world
  conditions:
    - { variable: hazard_observed, scope: env, operator: is_true }
    - { construct: PRIMARY_LABEL, values: ["VL", "L"] }
  blocked_skills: ["stand_by"]
  level: ERROR
  message: "The event happened and your appraisal does not account for it."
```

Only variables the domain actually publishes are visible. To ground on
something new, publish it from the domain's environment first -- never add a
domain name to `broker/` (Invariant 5, and the genericity test enforces it).

**Legacy syntax (single-construct):**

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `id` | string | Yes | -- | Unique rule identifier |
| `construct` | string | Yes | -- | Single construct key to check |
| `when_above` | list[string] | Yes | -- | Construct values that trigger the rule |
| `blocked_skills` | list[string] | Yes | -- | Skill IDs blocked when the rule triggers |
| `level` | string | No | `"ERROR"` | Enforcement level |
| `message` | string | No | "" | Explanation shown to the agent after an `ERROR` block. Give every blocking rule a non-blank message; see the [retry feedback guide](../guides/retry_feedback_guide.md). |

**Example (modern multi-condition):**

```yaml
thinking_rules:
  - id: high_threat_high_cope_no_increase
    conditions:
      - { construct: WSA_LABEL, values: ["H", "VH"] }
      - { construct: ACA_LABEL, values: ["H", "VH"] }
    blocked_skills: [increase_large, increase_small]
    level: ERROR
    message: "Demand increase BLOCKED: high scarcity + high adaptive capacity."
```

**Example (legacy single-construct):**

```yaml
thinking_rules:
  - id: high_threat_no_maintain
    construct: WSA_LABEL
    when_above: ["VH"]
    blocked_skills: [maintain_demand]
    level: WARNING
    message: "Water threat is Very High -- maintaining demand is suboptimal."
```

#### 2.4.3 identity_rules

Identity rules check agent state preconditions (boolean flags) and block
skills that violate physical or institutional constraints.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `id` | string | Yes | -- | Unique rule identifier |
| `precondition` | string | Yes | -- | State field name to check (must be boolean `true` to trigger) |
| `blocked_skills` | list[string] | Yes | -- | Skill IDs blocked when the precondition is true |
| `level` | string | No | `"ERROR"` | Enforcement level. Valid values: `ERROR`, `WARNING` |
| `message` | string | No | "" | Explanation message |
| `menu_filter` | bool | No | `true` | `true` takes the blocked skills off the menu before the agent answers. `false` leaves them on the menu, and the rule is checked only on the answer, so the agent can propose the action and is told why it was blocked. |
| `tell` | string | Only when told | -- | As in 2.4.2. |

**Example:**

```yaml
identity_rules:
  - id: elevated_already
    precondition: elevated
    blocked_skills: [elevate_house]
    level: ERROR
  - id: water_right_cap
    precondition: at_allocation_cap
    blocked_skills: [increase_large, increase_small]
    level: ERROR
    message: "Cannot increase demand -- already at maximum water right allocation."
```

#### 2.4.4 Governance Level Semantics

| Level | Behavior | Use When |
|-------|----------|----------|
| `ERROR` | Blocks the decision. Broker re-prompts the LLM with an `InterventionReport`. Counts toward `max_retries`. | Hard constraints -- physical impossibility, institutional prohibition |
| `WARNING` | Logged but decision proceeds. Appears in audit trail but does not trigger retry. | Soft guidance -- suboptimal choices, behavioral nudges |

**Important:** `WARNING` rules cannot change agent behavior in the default
governance loop, regardless of model size. This is architectural, not an
empirical property of small LLMs: a WARNING sets `valid=True` and leaves
`errors` empty, so the retry loop (`not all_valid`) never opens and the rule's
message never reaches the model (see `broker/core/_retry_loop.py` and
`broker/core/_advise.py`). It is still recorded in the audit trail. Use
`ERROR` for any rule that must change agent behavior.

#### 2.4.5 RuleCondition Evaluation (Advanced)

The `broker/governance/rule_types.py` module implements a more expressive
`RuleCondition` dataclass that supports four condition types:

| Condition Type | Context Key | Operators | Description |
|----------------|-------------|-----------|-------------|
| `construct` | `reasoning` | `in`, `==`, `!=`, `>`, `<`, `>=`, `<=` | Behavioral construct label check |
| `precondition` | `env_state`, then `state` | `==`, `!=` | Boolean/value state field check |
| `expression` | `env_state`, then `state` | `>`, `<`, `>=`, `<=`, `==`, `!=` | Numeric expression on world/state fields |
| `social` | `social_context` | `>`, `<`, `>=`, `<=`, `in` | Social context field check (e.g., adoption rate) |

`precondition` and `expression` search the environment plane before the agent
state plane (PR-6). Before that they read `context["state"]` only, so a rule
naming a variable the simulator publishes in `env_state` — the broker's declared
source of truth for world state — resolved to `None` and silently never fired.
A value that is still not found leaves the condition unsatisfied, which is the
one missing-value rule all three condition evaluators share.

**Valid operators for all condition types:**

| Operator | Description |
|----------|-------------|
| `==` | Equal to `values[0]` |
| `!=` | Not equal to `values[0]` |
| `>` | Greater than `values[0]` |
| `<` | Less than `values[0]` |
| `>=` | Greater than or equal to `values[0]` |
| `<=` | Less than or equal to `values[0]` |
| `in` | Value is a member of `values` list (default operator) |

#### 2.4.6 Rule modes: told, checked, both or neither

By default the broker checks a rule and the agent learns of it only when it
breaks it. `global_config.governance.rule_modes` sets this per rule, so that runs
can show which rules a model follows once it is told, and which still need the
check.

| Mode | In the prompt | Enforced |
|------|---------------|----------|
| `off` | No | No |
| `told` | Yes | No |
| `checked` (default) | No | Yes |
| `told_and_checked` | Yes | Yes |

```yaml
global_config:
  governance:
    rule_modes:
      water_right_cap: told

irrigator:
  prompt_template: |
    ...
    {told_rules}
    ...
  governance:
    strict:
      identity_rules:
        - id: water_right_cap
          precondition: at_allocation_cap
          blocked_skills: [increase_large, increase_small]
          tell: "You may not request more than {water_right} acre-feet a year."
```

- `tell` may use plain `{name}` fields; they are filled from the values the prompt
  template itself can use. All told rules of the active profile go where the
  template has `{told_rules}`, one line each, in file order (`identity_rules`, then
  `thinking_rules`).
- A rule that is `off` or `told` is still evaluated, and every proposal that breaks
  it is recorded (`unenforced_rules_broken_first` / `_last` in
  `docs/AUDIT_SCHEMA.md`). It is never enforced, whatever its `level` says.
- An `identity_rules` entry that is checked also takes the blocked option off the
  menu, unless it sets `menu_filter: false`. When the option is off the menu, the
  first-proposal count is not comparable with the same rule in a mode that is not
  enforced; compare the executed counts.
- Only YAML rules have modes. A check written in Python is not switched by this
  setting.

A setting that would not do what it says stops the run: an unknown rule id or mode,
a told rule without a usable `tell`, a rule the active profile does not have, a checked
mode for a rule whose `level` is `WARNING` (such a rule never blocks), a mode for a
rule that `governance.advise` turns into advice,
`advise_mode: feedback` together with a rule that is not enforced, a skill registry
precondition that would still block the action, and a prompt that does not contain
the told rules. `python -m broker.tools.validate_prompt` reports a missing
`{told_rules}` before the run.

`python -m broker.tools.rule_mode_report RUN_DIR ...` prints, per run, model and
rule, the mode and how often the first proposal and the executed action broke the
rule. When retries run out the default action runs, and it can break the rule too;
where the audit does not say, the decision is counted in `executed_unknown` and left out
of `executed_share`. It needs `audit.attempt_columns`, `audit.initial_proposal_columns`
and `audit.executed_skill_columns`.

---

### 2.5 Additional Top-Level Sections

These sections are optional and domain-specific.

| Section | Description |
|---------|-------------|
| `floodabm_parameters` | Domain-specific parameters for the flood ABM (PMT distributions, insurance rates, etc.) |
| `personas` | Behavioral cluster persona definitions (e.g., aggressive, conservative) with magnitude parameters |
| `memory_config` | Per-agent-type memory engine configuration (engine type, sensors, scorers) |
| `retrieval_config` | Memory retrieval strategy configuration (importance weighting, recency, top-k) |
| `social_memory_config` | Social memory and gossip configuration (gossip categories, importance threshold) |
| `metadata` | Version and provenance metadata for the configuration file |

---

## 3. Part 2 -- skill_registry.yaml

The `skill_registry.yaml` file defines the **action space** -- what skills
(abstract behavioral intentions) are available, who can use them, and under
what conditions. It is loaded by `SkillRegistry.register_from_yaml()`.

### Top-Level Structure

```yaml
skills:              # List of skill definitions
  - skill_id: ...
  - skill_id: ...

default_skill: ...   # Fallback skill when all proposals are rejected
```

### 3.1 Skill Definition Fields

Each entry in the `skills` list defines one skill.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `skill_id` | string | Yes | -- | Unique identifier (must match action IDs in `agent_types.yaml`) |
| `description` | string | No | "" | Human-readable description of the skill's behavioral intent |
| `eligible_agent_types` | list[string] | No | `["*"]` | Agent types permitted to use this skill. `"*"` = all types |
| `preconditions` | list[string] | No | [] | Boolean state preconditions (e.g., `"not at_allocation_cap"`) |
| `institutional_constraints` | object | No | {} | Domain-specific institutional rules (see Section 3.3) |
| `allowed_state_changes` | list[string] | No | [] | State fields this skill is permitted to modify |
| `implementation_mapping` | string | No | "" | Simulation engine command (e.g., `"sim.protect"`, `"env.execute_skill"`) |
| `output_schema` | object | No | {} | JSON Schema for expected output structure |
| `conflicts_with` | list[string] | No | [] | Mutually exclusive skill IDs (see Section 3.4) |
| `depends_on` | list[string] | No | [] | Prerequisite skill IDs that must be completed first (see Section 3.4) |

**Example (minimal):**

```yaml
skills:
  - skill_id: take_action
    description: "Take a protective action (costs resources but reduces risk)"
    eligible_agent_types: ["*"]
    preconditions: []
    institutional_constraints: {}
    allowed_state_changes:
      - protected
    implementation_mapping: "sim.protect"
```

**Example (production -- irrigation):**

```yaml
skills:
  - skill_id: increase_large
    description: "Aggressively increase water demand (8-20% change)."
    eligible_agent_types: ["irrigation_farmer"]
    preconditions:
      - "not at_allocation_cap"
    institutional_constraints:
      annual: true
      magnitude_type: "percentage"
      max_magnitude_pct: 20
      magnitude_default: 12
    allowed_state_changes:
      - request
      - diversion
    implementation_mapping: "env.execute_skill"
    output_schema:
      type: object
      required: [decision]
      properties:
        decision: { type: integer, enum: [1, 2, 3, 4, 5] }
    conflicts_with: []
```

### 3.2 default_skill

A top-level field specifying the fallback skill executed when:

- All governance retries are exhausted (proposal repeatedly rejected)
- LLM output cannot be parsed after `max_retries`
- The `REJECTED` fallback pathway is triggered

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `default_skill` | string | No | `"do_nothing"` | Skill ID to execute as fallback. Must exist in the `skills` list |

If specified but not found in the registry, a warning is logged and the
built-in default (`"do_nothing"`) is retained.

**Example:**

```yaml
default_skill: maintain_demand
```

### 3.3 Institutional Constraints

The `institutional_constraints` object within each skill definition encodes
domain-specific rules that the simulation engine enforces at execution time.

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `once_only` | bool | No | false | Skill can only be executed once per agent lifetime (irreversible actions) |
| `annual` | bool | No | false | Skill can be executed at most once per simulation year |
| `magnitude_type` | string | No | -- | Type of magnitude parameter. Valid values: `percentage`, `absolute`, `ordinal` |
| `max_magnitude_pct` | number | No | -- | Maximum magnitude as a percentage (when `magnitude_type: percentage`) |
| `magnitude_default` | number | No | -- | Default magnitude if LLM does not specify one |
| `cooldown_years` | int | No | -- | Minimum years between consecutive uses of this skill |
| `requires_approval` | bool | No | false | Whether institutional approval is required (e.g., buyout programs) |

**Example:**

```yaml
institutional_constraints:
  annual: true
  magnitude_type: "percentage"
  max_magnitude_pct: 8
  magnitude_default: 4
```

### 3.4 Conflict and Dependency Declarations

Skills can declare mutual exclusivity and prerequisite relationships.

#### conflicts_with

A list of skill IDs that cannot be executed in the same turn as this skill.
When multi-skill mode is enabled, the broker validates that primary and
secondary skills do not conflict.

```yaml
conflicts_with: [buyout_program]  # Cannot elevate and buyout in same turn
```

#### depends_on

A list of skill IDs that must have been successfully executed (in a prior
turn) before this skill becomes available. Used for composite or phased
actions.

```yaml
depends_on: [apply_for_grant]  # Must have applied for grant before elevating
```

---

## 4. Cross-Reference: Loading Logic

### AgentTypeConfig (agent_types.yaml)

Implemented in `broker/utils/agent_config.py`. Key methods:

| Method | Returns | Description |
|--------|---------|-------------|
| `AgentTypeConfig.load(yaml_path)` | `AgentTypeConfig` | Singleton loader with per-path cache |
| `.get(agent_type)` | dict | Full config dict for an agent type |
| `.get_shared(key)` | Any | Value from the `shared` section |
| `.get_governance_retries()` | int | `global_config.governance.max_retries` (default: 3) |
| `.get_governance_max_reports()` | int | `global_config.governance.max_reports_per_retry` (default: 3) |
| `.get_governance_retry_feedback_mode()` | str | `global_config.governance.retry_feedback_mode` (default: `"full"`; `"full"`/`"placebo"`/`"silent"`, raises on any other value) |
| `.get_governance_plain_action_names()` | bool | `global_config.governance.plain_action_names` (default: false); shows `increase demand` instead of `increase_demand` in retry reports |
| `.get_governance_hide_registry_backstop_reports()` | bool | `global_config.governance.hide_registry_backstop_reports` (default: false); suppresses duplicate registry backstops from retry text after an identity-rule block, without removing them from audit results |
| `.get_governance_summary_counts_python_checks()` | bool | `global_config.governance.summary_counts_python_checks` (default: false); counts Python-check blocks (named by `rule_id`, no `rules_hit`) in `governance_summary.json` |
| `.get_governance_summary_counts_per_decision()` | bool | `global_config.governance.summary_counts_per_decision` (default: false); counts each blocking rule once per decision and each blocked decision once in `governance_summary.json` |
| `.get_llm_retries()` | int | `global_config.llm.max_retries` (default: 2) |
| `.get_reflection_config()` | dict | Merged reflection config (global > shared > defaults) |
| `.get_valid_actions(agent_type)` | list[str] | All valid skill IDs and aliases for the agent type |
| `.get_action_alias_map(agent_type)` | dict | Maps aliases (lowercase) to canonical skill IDs |

**Resolution priority:** `global_config` > `shared` > built-in defaults.

**Agent type resolution:** If `agent_type` is not a direct key, the loader
tries splitting on `_` and matching the first segment (e.g., `household_mg`
resolves to `household`).

### SkillRegistry (skill_registry.yaml)

Implemented in `broker/components/governance/registry.py`. Key methods:

| Method | Returns | Description |
|--------|---------|-------------|
| `SkillRegistry.register_from_yaml(path)` | None | Loads all skills and sets `default_skill` |
| `.get(skill_id)` | `SkillDefinition` or None | Retrieve a skill definition |
| `.exists(skill_id)` | bool | Check if a skill is registered |
| `.get_default_skill()` | str | Get the default fallback skill ID |
| `.check_eligibility(skill_id, agent_type)` | `ValidationResult` | Verify agent type can use the skill |

### GovernanceRule (rule_types.py)

Implemented in `broker/governance/rule_types.py`.

| Method | Returns | Description |
|--------|---------|-------------|
| `GovernanceRule.evaluate(skill_name, context)` | bool | True if rule should block the skill |
| `RuleCondition.evaluate(context)` | bool | True if single condition is satisfied |

The `context` dictionary passed to `evaluate()` has three sub-dictionaries:

```python
context = {
    "reasoning": {"TP_LABEL": "VH", "CP_LABEL": "L", ...},  # LLM construct outputs
    "state": {"elevated": True, "relocated": False, ...},     # Agent state
    "social_context": {"adoption_rate": 0.4, ...}             # Social context
}
```

---

## 5. Complete Minimal Example

### agent_types.yaml

```yaml
# Minimal agent_types.yaml for a two-skill scenario
global_config:
  memory:
    window_size: 3
  llm:
    num_ctx: 4096
    num_predict: 1024
    max_retries: 2
  governance:
    max_retries: 2
    max_reports_per_retry: 2

shared:
  rating_scale: |
    ### RATING SCALE:
    VL = Very Low | L = Low | M = Medium | H = High | VH = Very High

  response_format:
    delimiter_start: "<<<DECISION_START>>>"
    delimiter_end: "<<<DECISION_END>>>"
    fields:
      - { key: "threat_appraisal", type: "appraisal", required: true,
          construct: "TP_LABEL",
          reason_hint: "How threatened do you feel?" }
      - { key: "coping_appraisal", type: "appraisal", required: true,
          construct: "CP_LABEL",
          reason_hint: "How well can you cope?" }
      - { key: "decision", type: "decision", required: true }

agent_types:
  simple_agent:
    prompt_template: |
      You are a resident deciding how to prepare for a potential hazard.
      Your current situation: {situation}

      Choose one action:
      1. take_action -- Spend resources to protect yourself
      2. do_nothing -- Wait and see

      {response_format}
    governance:
      profile: strict
      rules:
        - rule_id: already_protected
          description: "Cannot take_action if already protected"
          conditions:
            - construct: "protected"
              operator: "eq"
              value: true
          action: "block"
          fallback_skill: "do_nothing"
          message: "Already protected -- no need to act again."
```

### skill_registry.yaml

```yaml
# Minimal skill_registry.yaml
skills:
  - skill_id: take_action
    description: "Take a protective action (costs resources but reduces risk)"
    eligible_agent_types: ["*"]
    preconditions: []
    institutional_constraints: {}
    allowed_state_changes:
      - protected
    implementation_mapping: "sim.protect"

  - skill_id: do_nothing
    description: "Do nothing this round"
    eligible_agent_types: ["*"]
    preconditions: []
    institutional_constraints: {}
    allowed_state_changes: []
    implementation_mapping: "sim.noop"

default_skill: do_nothing
```

---

## Appendix: Construct Label Normalization

The governance engine normalizes free-form LLM outputs to standard labels
before rule evaluation. The following mappings are applied:

| Raw Output | Normalized |
|------------|------------|
| `"Very Low"`, `"VERYLOW"`, `"VERY_LOW"` | `VL` |
| `"Low"`, `"LOW"` | `L` |
| `"Medium"`, `"MED"`, `"MODERATE"` | `M` |
| `"High"`, `"HIGH"` | `H` |
| `"Very High"`, `"VERYHIGH"`, `"VERY_HIGH"` | `VH` |

This normalization is performed in `GovernanceRule._normalize_label()` and
ensures robust rule matching regardless of how the LLM phrases its appraisals.

---

*Document generated for WAGF v2. See `broker/governance/rule_types.py`,
`broker/components/governance/registry.py`, and `broker/utils/agent_config.py`
for authoritative implementation details.*
