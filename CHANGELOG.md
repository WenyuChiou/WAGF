# Changelog

All notable changes to the Water Agent Governance Framework (WAGF) will be
documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Removed

- Renamed the irrigation configurations to `with_validator` and `without_validator` (since merged into `simple`, see Changed) and removed their superseded copies.
- Retired ungrounded and partly grounded reflection in the single-agent flood and irrigation runners on 2026-11-27. Both require all four grounding settings to be true. Earlier runs are no longer supported.

- Retired `legacy` and `neutral` retry wording and `explicit` and `neutral` decision memory lines on
  2026-11-27. All runners use `intervention_framing: plain` and `rejection_line_style: executed`.
  Runs using the retired wording are no longer supported. Retries after an answer that could not be
  parsed now also use the plain wording; before, they always used the legacy text. The memory line
  reads "Action carried out: X." in every runner, including the multi-agent flood case and
  `examples/governed_flood`. The two values are read without regard to case or surrounding spaces.

### Added

- `global_config.governance.rule_modes` sets each YAML rule to `off`, `told`, `checked` (the default) or `told_and_checked` (2026-12-21). A told rule is stated in the prompt by its `tell:` sentence, where the template has `{told_rules}`; a rule that is not checked is still evaluated and recorded. Prompts, checks and audit columns are unchanged when the key is absent. `broker.tools.rule_mode_report` prints how often each rule was broken, per run. See `docs/references/yaml_configuration_reference.md` section 2.4.6.
- `global_config.governance.stable_option_ids` (default off) keeps each action's number when an option is taken off the menu, and accepts only an offered number as the decision (2026-12-24). A response that is not one JSON object with an offered number is rejected and the model is asked again; for a first answer the new prompt says what was wrong and which numbers are offered. It cannot be combined with `shuffle_options`. With it on, the built-in `mock` model picks from the numbered option lines. See "Fixed option numbers" in `docs/references/yaml_configuration_reference.md`.
- `menu_filter: false` on an `identity_rules` entry leaves the blocked option on the menu and checks the rule only on the answer (2026-12-24). The default, `true`, takes the option off the menu as before. A value that is not true or false, or `menu_filter` anywhere but on an identity rule, stops the run at load.
- `memory.display_order: chronological` prints memories oldest first by their stored year (by stored order when none has a year), then reflections (2026-12-24). An engine that returns plain text instead of dated entries raises.
- `broker.tools.rule_effect_split` splits the difference between a run with rules and a run without them into the part each rule causes and the part that comes from different choices (2026-12-21). It calls no LLM: it replays the recorded choices in the case's own model, and it refuses a pair whose logs that model does not reproduce. A case supplies one adapter class; the reservoir and irrigation examples have one. See `docs/guides/rule_effect_guide.md`.
- Framework options so that two cases can share one memory and reflection design through configuration (2026-11-29). Defaults are unchanged.
  - `memory.display_order`, set per agent type: `salience` (the default, sorted by importance as before) or `engine` (lines printed in the order the memory engine returns them). Any other value raises. `MemoryProvider` records it in the context, and both `TieredContextBuilder` formatting sites read it. An opt-in `audit.context_snapshot` now also shows `memory_display_order`.
  - `MemoryProvider.decision_memory(agent)` returns the same memory items as `provide`, so a year-end reflection can read what the decision prompt showed.
  - `grounded_reflection_input(...)` in `broker/components/cognitive/reflection.py` builds a reflection's input from three sources: the years the decision prompt showed, the years the last stored reflection's fact lines named, and the year just ended. Each year gets one line, oldest first, and the case supplies the callbacks. `examples/single_agent/tests/test_reflection_input_parity.py` checks that it gives the frozen flood runner's input; the flood code is not changed.
  - `LessonProblem.blocking` (default False). A case's lesson check marks a problem as blocking, and a blocking problem gets one retry before the lesson is dropped. The old code `foreign_figure` still blocks.
- `v3_metrics.py metrics` reports five more groups of per-run and per-arm tables, report only (2026-11-29; never gated, no rule, no statistical test): R6a first-stated ACA and "ACA low yet increase", R6b how decisions blocked on the first attempt end (program default, own keep, decrease or increase, other), R6c the High or Very High share of the first-stated scarcity rating against disabled at the same water situation, R6d supply-rule blocks by case, and R6e cost rows (program-default share, LLM calls when the audit has `llm_calls_total`, retries). Definitions: `examples/irrigation_abm/docs/v3_metrics.md` section 15.
- **Every run keeps a complete, checkable record, and no setting turns it off** (`docs/RUN_RECORDS.md`).
  `ExperimentRunner` always writes `llm_calls.jsonl` (each model call's full prompt and reply, options,
  token counts, `done_reason`, per-call seed), and the manifest gains UTC start and end times, the machine
  and Ollama state at launch and at finalize (GPU, CPU, `sys.executable`, `/api/ps` size, GPU share and
  context length, `cpu_offload`), truncation counts, `model_roles`, `execution_order`, `resolution_policy`
  (retry limits, what happens when they run out, parse-failure and retry-exhaustion counts and rates),
  repo-relative config and launch paths, and sha256 for every declared input file
  (`runner.declare_input_files` or `global_config.provenance.input_files`). A non-mock run on a dirty WAGF
  tree refuses to start unless `--allow-dirty-tree` is given (recorded). A record that cannot be written
  stops the run. At finalize the single list in `broker/utils/provenance_requirements.py` is checked and
  `provenance_complete` / `provenance_missing` and `submission_ready` / `submission_blockers` are written to
  the manifest and `run_integrity.json`; the case runners, the other example runners and `python -m
  broker.run` exit 3 when the records are incomplete. Optional `global_config.llm.sampling_seed: per_call`
  sends Ollama a stable per-call seed (same for the with-rules and without-rules arms; default off, on in
  the flood and irrigation executed configs). Both irrigation executed variants set
  `audit.retry_prompt_columns: true`. Decisions are unchanged (frozen guard: every arm unchanged).
- **`global_config.governance.intervention_framing: plain` keeps log labels out of the retry text.** The agent
  sees no governance header, no severity tag (`[ERROR]`), no "was BLOCKED", no "violations", no section title,
  no Suggestion line and no `[!NOTE]` tag; each report is one line naming the agent's own choice and the rule's
  reason, and an unreadable answer gets one line saying the response format was not followed. The labels stay in
  the logs and the audit, which read the validation results.

### Changed

- The irrigation simple prompt's adaptive-capacity points now name a gain and a risk for every action.
  - "Benefit of Keeping: what you gain by requesting the same amount you received last year." becomes "Benefit of Each Option: what you would gain from each action (more water to produce with if you ask for more and it is delivered, the same amount you received last year if you keep your request, or a smaller shortfall if you ask for less when water is short)."
  - "Cost of Change: what you would risk by changing your request (a larger shortfall if you ask for more than is delivered, or less water to produce with if you ask for less)." becomes "Cost of Each Option: what you would risk with each action (a larger shortfall if you ask for more than is delivered, missing water you could have used if you keep your request when more is available, or less water to produce with if you ask for less)."
  - The full-mode prompt is unchanged. The frozen-guard irrigation fixtures were regenerated; flood and multi-agent fixtures are unchanged.
- Two more irrigation wording changes (2026-11-29):
  - The aggressive persona sentence ends "than other users are" instead of "than more cautious users are" (same comparison: Hung and Yang's two conservative clusters). Only the four aggressive golden-prompt digests in `test_v3_prompt.py` change.
  - The irrigation `reflection.topic` is "your water supply and your choices" instead of "your water supply and your requests" (both `agent_types.yaml` files; the framework question is unchanged). The docs that quote the irrigation topic as an example follow; the broker reflection tests keep their own sample topic.
- Two prompt wording fixes (2026-11-29):
  - The one-agent reflection prompt's record heading is now "Your record (kept with your answer; do not repeat it):", and the answer instruction ends "your record is stored with your answer." The record can list several years, so the old heading "What happened this year" was wrong. This changes the flood and irrigation reflection prompts. `v3_metrics.py` still reads the old headings, so runs made before the change can still be checked.
  - The irrigation supply-rule message no longer says "shared in proportion to requests" twice. When the stated reason already says it (any reason containing "in proportion to requests": a sub-basin with two or more users, the Upper Basin natural-flow backstop, the Upper Basin delivery capacity, Lake Mead, alone or with the junior-tier ceiling), the last sentence gives only what a larger request would do: "A larger request would raise your share only by lowering the deliveries of other users in ...; it would not add water to ...". The same applies to the S1 increase text and to the Lower Basin junior-tier sentence. `_sharing_sentence(context, reason_states_sharing=False)` keeps the full sentence by default; the zero-delivery and lone-member sentences are unchanged.
  - The frozen-guard fixtures were regenerated for the new reflection wording.
- Irrigation now uses the flood case's framework settings for memory, reflection and retry (2026-11-29). Both `agent_types.yaml` files set:
  - `display_order: engine`: two older significant lines, then the last five years from oldest to newest, then the latest reflection;
  - `keepfix_package.MB: false` and no `recall_skip_key`, so fully met years are shown;
  - `consolidation_threshold: 0.0` and `significant_tie_break: recent`;
  - `feasible_set_feedback: false`: a retry no longer lists the actions that pass every rule.

  The case-side `IrrigationContextBuilder` sort is removed. The year-end reflection's input is built with `grounded_reflection_input` from `MemoryProvider.decision_memory`, and every line's text comes from a per-agent year record. The `foreign_figure` check is built with `blocking=True`. A reflection fact line now compares the request with the year before whenever the agent's record has that year (before, only when that year was among the listed lines). If the year-end reflection and `pre_year` build different outcome lines for one year, the run stops. The manifest records `display_order`, `significant_tie_break` and `consolidation_threshold`.

  Irrigation prompts change: memory selection, order, the reflection input and the retry text. The irrigation frozen-guard fixtures are regenerated (in the strict guard run, decisions that end at the program default after retries go from 13 to 20 once the retry stops listing the passing actions); flood's are unchanged. A 15-year, 78-agent scripted mock showed 0 memory-order breaks (67 before) and 0 of 352 retries listing feasible actions (352 before). Runs made before this change are reproduced from 5ae9383c.
- The irrigation `minimum_utilisation_floor` rule message now reads the floor share (`{floor_share:.0%}`,
  the same format as the option note), so the retry text and the option note state the same percent. At the
  default 0.10 the text is unchanged. `run_experiment.py` renders it into `resolved_agent_types.yaml` and no
  longer refuses `--min-utilisation-fraction` other than 0.10; a config whose floor message lacks the
  placeholder is still refused at any other value.
- The irrigation beneficial-use limit (spec item 49) now follows `--governance-mode`. It is on exactly when
  the selected profile lists the `beneficial_use_limit` identity rule (`strict`, `feasibility_only` and the new
  `use_limit_only`); the profile `disabled` no longer has it, and the YAML key
  `irrigation_farmer.beneficial_use_limit.enabled` is removed (a config that still has it is refused). New
  profile `use_limit_only` is `disabled` plus the limit: no thinking rules and no irrigation code checks
  (the profile stays available). `config_variants/with_validator` and `config_variants/without_validator`
  are merged into `config_variants/simple` (they differed only in that key); the frozen guard's irrigation arms
  are now `strict` and `disabled`. Behaviour change: the old command `--governance-mode disabled --config-dir
  .../with_validator` now runs WITHOUT the limit; use `--governance-mode use_limit_only`.
  The manifest still records `beneficial_use_limit: {spec_item, enabled, beneficial_use_margin}`, and
  `v3_metrics` reads the arm `use_limit_only` and checks the limit per arm instead of one setting across runs.
  Frozen guard: every arm unchanged.
- Grounded one-agent reflections are stored as `<facts> Looking back: <answer>` instead of `<facts> Lesson: <answer>`, so later decision prompts no longer show the word "lesson"; `split_stored_reflection` reads both labels, so runs made before this change analyse the same. The flood and irrigation `persona_instruction` no longer repeats "first person" (the framework line already says it), and their shipped configs drop the unread `reflection.method` and the unread flood `reflection.triggers`.

- The stored label is now `My thoughts:` (`<facts> My thoughts: <answer>`). `Looking back:` echoed the reflection question ("Look back on your recent years."), and gemma3:4b opens most answers with "Looking back,", so later decision prompts read "Looking back: Looking back, ...". `split_stored_reflection` reads `My thoughts:`, `Looking back:` and `Lesson:`, so earlier runs analyse the same. The flood and irrigation frozen-guard fixtures are regenerated.

- `broker.run` and the domain scaffold now use the neutral one-agent question frame and `reflection.topic`; `reflection.questions` is retired on this path (old runs are no longer supported). Multi-agent flood and `governed_flood` remain unchanged for now.

- One-agent reflection now asks "What do your recent years tell you about <topic>?"; domains set
  `reflection.topic`, the prompt asks for an answer rather than a lesson, and the reply key is `answer`.
  `reflection.questions` is retired for this path (raises; old runs are no longer supported).
  Batch and `broker.run` reflection are unchanged for now.
- The irrigation simple prompt (`with_validator`, `without_validator`) no longer shows the generic
  "### RATING SCALE ... VL = Very Low | ... | VH = Very High" block. The prompt already explains each
  five-level rating in plain words, and "Very Low" read backwards for water scarcity (VL = abundant).
  The full-information prompt under `config/` keeps the block.
- **Flood and the irrigation `simple_executed` / `simple_nolimit_executed` configs use the `plain` framing, and
  their rule messages no longer say "blocked"** (for example "Under the rule on severe-threat response, doing
  nothing is not available in this decision: ..."). The irrigation shortage-sharing message, written by
  `supply_gap_block_increase` for every config, now starts "Under the shortage-sharing rule, an increase is not
  available this year: ...". The frozen guard's flood mock recognises the plain retry header. Frozen fixtures
  updated on purpose: flood strict (new retry text, so the prompt-hash mock answers retries differently from
  year 2 on), flood silent (logged reason text only, decisions unchanged) and irrigation strict (logged reason
  text and two retry labels in year 2, decisions unchanged).
- **One year-end reflection prompt for single-agent flood and irrigation** (`ReflectionEngine.generate_reflection_prompt_one_agent`).
  It opens with the first sentence of the household's or farmer's decision-prompt persona, then "It is the
  end of <year>. Look back on your recent years and say what you learned.", the question, "Your recent
  years:", the program-written lines ("What happened this year (kept with your lesson; do not repeat it):"),
  the rules, the configured instruction, and asks for `{"lesson": "..."}`. The words "simulation", "agent"
  and "Reflection Assistant" and the `###` headings are gone from it. The correction note after a failed lesson
  check now reads "Your previous lesson cannot be used: <reasons>. Please answer again, taking the
  instructions above into account." Runs made before this change are no longer supported.
  `generate_batch_reflection_prompt` is unchanged and still serves the multi-agent flood batches, the
  ungrounded paths and `examples/governed_flood`. Frozen fixtures for flood and irrigation change because the
  reflection prompts do.
- Irrigation memory lines in the decision prompt are ordered on one scale: band importance (the unmet-share
  score), highest first, older first on ties, reflection last. Before, long-term lines were ordered by decayed
  importance and window lines by raw importance in one list, so a 60 percent unmet year about 11 years old
  printed below fully met recent lines. Which lines are shown, and the CSV `memory` column, are unchanged.
  Dead irrigation memory settings are removed from both `agent_types.yaml` files (`emotion_keywords`,
  `emotional_weights`, `source_weights`, `source_patterns`, `retrieval_weights`, `arousal_threshold`,
  `ema_alpha`, global `memory.window_size` and `memory.top_k_significant`, `reflection.importance_boost`);
  `engine_type`, `composed_retrieval`, `rejection_line_style` and `consolidation_probability` stay with a
  comment saying why they have no effect. `--memory-seed` has no effect while deterministic consolidation is
  on. Frozen guard: every case unchanged (its irrigation arms run 2 years, too short to show the new order).

### Fixed

- Run records for a cloud-provider model (`openai:`, `azure:`, `anthropic:`, `claude:`, `gemini:`) now
  list what the provider request carries. Before, `llm_params_resolved`, `model_roles` decoding options and
  the `llm_calls.jsonl` options copied the agent type's `llm_params`, so a run sending only the model, the
  prompt and temperature to OpenAI recorded top_p, top_k, num_ctx and num_predict as sent. Each provider
  now reports its request settings (`request_params`); the manifest entry lists them under the provider's
  own names and adds `not_sent` for the decoding settings the request did not carry. `done_reason` in
  `llm_calls.jsonl` now holds the provider's finish reason for cloud calls (it was always null). What is
  sent to a provider is unchanged, and local Ollama and mock runs record exactly what they did before.
- A run with failed model calls, or with `integrity_ok` false in `run_integrity.json`, is no longer
  marked `submission_ready`. Before, a run whose every call was refused (a spent API quota) exited 0
  and was marked ready. The call-log block gains `calls_with_error`, and the manifest gains
  `model_digest_at_finalize_error`.

## [0.7.0] - 2026-11-26

### Added

- `python -m broker.run CONFIG` is the one entry for every new case. It reads defaults and Python slots from a `global_config.run` block in the agent-types YAML, honours the memory engine and reflection settings in the YAML, refuses a prompt file it cannot read, and warns about undeclared prompt placeholders.
- Run records: the manifest gains `run_environment` (WAGF and dependency versions, OS, Ollama version), and `python -m broker.run` can refuse an unclean tree (`--strict-provenance`).
- Invariant 7 (rules correct only the current decision, `broker/INVARIANTS.md`): `executed` memory lines, a `governance_carryover` block in `run_integrity.json`, and the twin-run check `python -m broker.tools.check_governance_carryover <case.yaml>`.
- Rule conditions can use `expression:` over world values; coupling contracts can declare `relations` and feasibility bounds.
- Run integrity reports context-window pressure (`max_context_utilization` and near-limit counts); `python -m broker.tools.check_llm_transport RUN_DIR` reports model calls that failed after their retries.
- Coupling: `SubprocessModelConnector` (archetype C, JSON over stdin and stdout), the irrigation case wired to the coupling layer (default off), and an opt-in per-agent context guard.
- The irrigation v3 case, with hindcast runs and a simple information level.
- Generated parameter table `docs/references/parameter_table.md`; loading refuses unknown or dead keys.
- MkDocs user manual and the `templates/water_starter` reservoir template.
- Framework `none` for agents with no appraisal.
- 6W multi-dimensional actions (`SkillProposal.parameters`, `multi_param_action`, parameter-bounds validators, `proposed_param_<name>` audit columns), all default off.
- Opt-in audit columns: `initial_proposal_columns` (the first proposal before any retry), `retry_prompt_columns`, and five LLM cost and latency columns.
- Retry-feedback mode `silent` beside `full` and `placebo`; opt-in grounded year-end reflection and a separate decision reflection slot.
- `run_experiment.py --config-dir` and `run_flood.py --config-root` point a run at an isolated config tree; `compare_audit_csv --ignore-columns`; `WAGF_LLM_TIMEOUT` raises the Ollama call timeout.

### Changed

- Ollama thinking is disabled by default, with a per-run `--thinking-mode` override.
- Decision memory is five recent memories, up to two older ones and one latest reflection in the irrigation case and the flood case.
- `scaffold_domain` writes `world.py` and a `global_config.run` block instead of a runner; run the case with `python -m broker.run`.
- The manifest records the model digest once at launch and the LLM sampling parameters actually sent.

### Fixed

- Python checks (registered checks and `custom_validators`) now reach `governance_summary.json`.
- The flood `flood_threshold` changes only after an approved and executed outcome.
- Coupled irrigation runs keep the environment's action context, so they write the same memory lines as uncoupled runs.
- OpenAI and Anthropic providers work with current models.
- The governed flood example runs from a fresh clone.
- The validator fallback is domain-neutral and `RandomGraph` uses its own seeded generator.

Changes before 0.7.0 are not listed here; this repository starts at the state after 0.7.0.
