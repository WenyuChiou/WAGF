# WAGF Framework Invariants

**Status**: authoritative — any change here requires review against `broker/tests/test_framework_invariants.py`.

**Audience**: anyone adding a new memory engine, audit column, cognitive module, social signal, validator module, or domain adapter under `broker/`.

**Why this document exists**: on 2026-04-19 flood cross-model experiments shipped with a degraded memory pipeline (retrieved memories silently stripped of salience metadata, audit log showing `emotion="neutral"` for every row). The root cause was not a single bug — it was the absence of framework-level contracts that would have made the degradation detectable. This document codifies the contracts that must hold. If you catch yourself writing code that violates one of these, stop and either (a) revise your code, (b) revise this document with review, or (c) document a temporary exception in the code with an explicit expiry.

---

## Invariant 1 — Memory type contract

### Contract
```
MemoryRecord: TypedDict / dataclass with at minimum:
  - content:    str                # human-readable text
  - emotion:    str                # classification from domain emotion vocabulary
  - importance: float              # [0.0, 1.0], computed or authored
  - source:     str                # {personal, neighbor, community, abstract}
  - timestamp:  int                # simulation step or year
  - metadata:   Dict[str, Any]     # domain-specific extensions

MemoryEngine.retrieve(...) -> List[MemoryRecord]
MemoryEngine.retrieve_content_only(...) -> List[str]   # compatibility helper only
```

### Rules
1. Any subclass of `MemoryEngine` MUST preserve metadata in `retrieve()`. Returning bare `List[str]` from `retrieve()` is forbidden.
2. Callers that need `List[str]` for string-formatting MUST explicitly call `retrieve_content_only(...)`. The intent to discard metadata must be visible at the call site.
3. `add_memory(agent_id, content, metadata)` and `add_memory_for_agent(agent, content, metadata)` MUST both route through the same internal classification path (see Invariant 3).
4. If `metadata` is absent when adding a memory, the engine MAY invoke a classifier (e.g., `_classify_emotion`) to infer it, but MUST NOT silently discard missing fields by substituting arbitrary defaults. The inferred value MUST be distinguishable from a missing value via a marker (e.g., `metadata["emotion_inferred"] = True`).

### Detection / enforcement
- `broker/tests/test_framework_invariants.py::TestMemoryTypeContract` — the
  actual guard (there is no `test_memory_engine_contract`; that name does
  not exist in the repo, verified by grep). It hardcodes
  `HumanCentricMemoryEngine` in both its test methods
  (`test_humancentric_retrieve_returns_list_of_dicts_with_metadata` and
  `test_retrieve_content_only_returns_list_of_strings`) and asserts a
  synthetic critical memory preserves its `emotion` field through
  `retrieve()`. It does NOT iterate every `MemoryEngine` subclass, so Rule 1
  above ("Any subclass of `MemoryEngine` MUST preserve metadata in
  `retrieve()`") is currently guarded only for `HumanCentricMemoryEngine`.
  TODO: a new subclass that violates Rule 1 will not be caught by this test
  suite unless it is added by name.
- Base `MemoryEngine.__init_subclass__` annotation-level check: **NOT IMPLEMENTED**
  (confirmed 2026-06-10 — the gate described here was never built; see the
  documented WindowMemoryEngine exemption below, which replaces it for window.
  Any new engine is covered only by the test above, so extend that test when
  adding an engine.)

### Known current state (as of 2026-04-19)
- Base `retrieve()` declares `List[str]` return — this is the legacy contract being repaired on `feat/memory-pipeline-v2` by Codex. Target state is `List[MemoryRecord]`.
- `retrieve_content_only()` already exists (`broker/components/memory/engine.py:53-68`) as the compatibility helper.
- `AsyncKnowledgeGraph.sync_to_memory` (`broker/components/social/knowledge_graph.py`) stamps `origin="social"` for `OriginGate`, maps `source` to `"neighbor"` (`visibility="neighbors"`) or `"community"` (`"global"`, `"followers"`, `"direct"`), and omits hardcoded `"emotion"` (delivering at most once per observer per period and channel filter via `_channel_cursor_period`).

### Documented exemption: WindowMemoryEngine (2026-06-10, architecture review P1-8)
- `WindowMemoryEngine.retrieve()` returns `List[str]` and is **explicitly
  exempt** from Rule 1. Rationale: window is the runner's silent default
  fallback engine, it stores no metadata to preserve, and its production
  consumers (`broker/components/analytics/interaction.py:343/355/379`,
  `broker/components/context/providers.py:144`) consume plain strings —
  flipping the return type would break live paths for zero metadata gain.
  Window is the **content-only** engine; any domain needing
  emotion/importance/source metadata MUST select `humancentric` (the
  metadata-bearing production engine). The `__init_subclass__`
  annotation check described under Detection was never implemented; this
  documented exemption replaces it for window. The exemption is CLOSED to
  new members — new engines must satisfy Rule 1.

---

## Invariant 2 — Audit integrity contract

### Contract
Every column in an audit CSV MUST correspond to one of:
- A real upstream signal, populated by at least one production code path.
- An explicit "reserved for future" column, documented in the schema with owner + expected-populator date.

### Rules
1. `AuditWriter` MUST NOT hardcode placeholder values that look like real data. `"neutral"`, `0.0`, `"personal"`, `False` are examples of values that silently mask missing upstream data — these MUST be replaced with explicit sentinels (`None`, `"UNSET"`, `NaN`) when the upstream is absent.
2. If a column's upstream is known to be absent for a given experiment (e.g., cognitive module parked for V2), the AuditWriter MUST emit ONE WARNING at experiment start naming the absent column(s); it MUST NOT write a placeholder value on every row.
3. Every column name in the audit schema MUST have at least one grep-locatable assignment in `broker/` or `examples/<domain>/` code. Orphan columns (declared but never written) are forbidden.
4. Aggregated columns (e.g., `mem_top_emotion` = max-frequency over retrieved memories) MUST document in the schema that they are aggregates, not per-row observations. Per-memory detail, if needed, belongs in a separate JSONL sidecar, not collapsed into single CSV cells.

### Detection / enforcement
- `broker/tests/test_framework_invariants.py::TestAuditSentinelDetection` (`test_constant_neutral_emotion_flagged`) — reproduces the exact 2026-04-19 flood leak pattern (every row carrying `mem_top_emotion="neutral"`) and asserts `detect_audit_sentinels` fires a warning naming the column and the constant value.
- `broker/tests/test_framework_invariants.py::TestDormantFieldPolicy` (`test_audit_aggregate_keys_have_upstream_writers`) — grep-scans that every audit aggregate dict key (`memory_audit`, `social_audit`, `cognitive_audit`, `rule_breakdown`) has at least one writer in `broker/` production code, or is listed in `_RESERVED_DICT_KEYS`.
- Runtime: `AuditWriter.finalize()` checks for suspicious constancy (same value across 100+ rows) and logs WARNING.
- **Phase 6G (2026-05-15)**: audit CSV column ordering + per-row schema is computed by the module-level functions `trace_to_csv_row()` and `compute_csv_fieldnames()` in `broker/components/analytics/audit.py`. These are the single source of truth used by BOTH the live writer (`GenericAuditWriter._export_csv`) and the crash-recovery CLI (`broker.tools.recover_csv_from_jsonl`). Any schema change MUST update both consumers via the shared functions — drift between live-finalized CSV and crash-recovered CSV is enforced against by `tests/test_recover_csv_from_jsonl.py::test_recovered_csv_matches_live_finalize_schema`.

### Known current state
- `broker/core/_audit_helpers.py:64` hardcodes `{"emotion": "neutral", "source": "personal"}` — being fixed by Codex Fix D on `feat/memory-pipeline-v2`.
- `broker/components/analytics/audit.py:325-330, 351-359` hardcodes `cog_*` and `social_*` defaults to `0` / `False` / `""` when upstream dicts absent — **will be fixed in Phase D of this plan** by replacing with `None` sentinels and one-time WARNING.
- `fallback_activated` column writer side: both the live audit writer (`broker/core/_audit_helpers.py`, including corrected truth under `global_config.audit.corrected_status_columns`) and `trace_to_csv_row()` (`broker/components/analytics/audit.py`, with status-string fallback for legacy traces) populate `fallback_activated`.
- **`fallback_activated` semantic change (intentional bug-fix of the flaw-4 schema inconsistency):** the status-string inference set now includes `"REJECTED_FALLBACK"` (old set was only `FALLBACK`/`fallback`/`MODIFIED`). This is the *correct* behaviour — a `REJECTED_FALLBACK` decision genuinely did activate the fallback skill. **Consequence for crash recovery:** running `broker.tools.recover_csv_from_jsonl` on a JSONL trace written before this change will set `fallback_activated=True` for rows whose `approved_skill.status == "REJECTED_FALLBACK"`, whereas the original on-disk CSV (written by the old buggy logic) holds `False` for those same rows. IBR is computed from `proposed_skill` (proposal-level) and the fallback rate is read from the `status` column directly; nothing reads the `fallback_activated` column. Do NOT naively diff a recovered CSV's `fallback_activated` column against an old on-disk CSV's — they will differ by exactly the REJECTED_FALLBACK rows, by design.

---

## Invariant 3 — API consistency contract

### Contract
Parallel API methods on the same domain concept MUST preserve identical metadata semantics.

### Rules
1. If two methods `foo(x, ...)` and `foo_for_y(y, x, ...)` exist and operate on the same concept, both MUST route through the same internal classification / validation path. The only legitimate difference should be which contextual inputs are available (e.g., whether an agent object is passed for per-agent emotion keyword overrides).
2. Prefer a single API with an optional `agent: Optional[BaseAgent] = None` parameter over two methods. Dual methods are allowed only when the two use cases have genuinely incompatible signatures; never for convenience.
3. Domain-facing code (examples/<domain>/) SHOULD call the agent-aware variant; if it must use the non-agent variant, it MUST pass explicit `metadata={"emotion": ..., "importance": ..., "source": ...}` to avoid fallback to a different classifier.

### Detection / enforcement
- `broker/tests/test_framework_invariants.py::TestParallelAPIConsistency` (`test_add_memory_and_add_memory_for_agent_classify_identically`) — adds the same content through both `add_memory` and `add_memory_for_agent`; asserts stored emotion classification is identical.
- Code review checklist in `CONTRIBUTING.md` (to be added): "Does this new method have a parallel variant? If yes, do both route through `_classify_metadata`?"

### Known current state
- `HumanCentricMemoryEngine.add_memory` vs `add_memory_for_agent`: the two methods diverge in emotion classification because `_classify_emotion(content, agent=None)` uses different keyword map than `_classify_emotion(content, agent=agent)`. Fix approach: introduce `_classify_metadata(content, agent=None, metadata=None)` as the single internal path both methods call.

---

## Invariant 4 — Dormant code policy

### Contract
Schema fields, dataclasses, and code paths MUST be either production-live or explicitly marked as reserved / deprecated.

### Rules
1. Audit CSV columns MUST be populated by at least one production code path OR declared in a `reserved_columns.yaml` with an owner and expected activation date.
2. Dataclasses defined but never constructed in production code MUST be marked `@deprecated` with a migration path in the docstring.
3. Abstract methods in protocols MUST have at least one concrete implementation imported in the default production graph. If a protocol has zero implementations, it MUST be removed or moved to an `experimental/` folder.
4. Constructor parameters accepted but never used MUST either be removed or documented in the docstring with a TODO for activation.

### Detection / enforcement
- `broker/tests/test_framework_invariants.py::TestDormantFieldPolicy` (`test_audit_aggregate_keys_have_upstream_writers`) — ties audit columns to writer grep results (same test as Invariant 2 rule 3).
- Manual review: quarterly scan for `@deprecated` markers older than 6 months; decide to activate or remove.

### Known current state (dormant items identified by 2026-04-19 audit)
- `broker/components/cognitive/trace.py::CognitiveTrace` — populated by `UniversalCognitiveEngine` (`broker/components/memory/universal.py`) for research runs, whereas `python -m broker.run` uses `WindowMemoryEngine` / `HumanCentricMemoryEngine` with audit-level `cognitive_audit`.
- `broker/components/cognitive/adapters.py::DomainReflectionAdapter` — no longer dormant: `broker/components/cognitive/reflection.py::compute_dynamic_importance` delegates to the registered `DomainPack.compute_importance` when available. The hardcoded flood block was removed in Phase 6H Item 9; a domain supplies importance scoring through its `DomainPack` or adapter.
- `broker/components/memory/engines/hierarchical.py::_consolidate` — no-op stub. Module already `@deprecated`; cleanup deferred to a separate hygiene pass.

---

## Invariant 5 — Domain-genericity contract

### Contract
Every generic `broker/` subtree MUST be domain-agnostic. The only non-generic trees are `broker/domains/<domain>/` (the domain home) and `broker/tests/`. Domain-specific logic belongs in `examples/<domain>/`, `broker/domains/<domain>/`, or behind `Adapter` protocol implementations.

### Rules
1. No field names like `elevated`, `flood_count`, `WSA_LABEL`, `insurance`, `drought_tier` may appear in any generic `broker/` Python code unless:
   - Inside a `domain_adapters/` sub-directory, OR
   - Inside a generic `custom_attributes: Dict[str, Any]` pass-through field, OR
   - On the explicit `_ALLOWLIST_PATTERNS` list in `broker/tests/test_framework_invariants.py::TestDomainGenericity` with a justification comment.
2. Emotion keyword maps, importance heuristics, and validator rule sets MUST be injectable via domain adapter protocols — never hardcoded with one domain's vocabulary in generic code.
3. If a generic module has "default behavior for one particular domain" baked in, that behavior MUST be moved to an explicit default adapter that can be swapped.
4. Default skill names (e.g., `do_nothing`, `maintain`) MUST come from configuration, not from `broker/components/governance/registry.py` constants.

### Detection / enforcement
- `tests/test_domain_genericity.py` — Phase 6A landing tests covering registry default + retriever fallback.
- `broker/tests/test_framework_invariants.py::TestDomainGenericity` — parametrized grep-style sweep of every generic `broker/` subtree against `_DOMAIN_TOKENS`. The 2026-05-20 harness-engineering audit fixed two bugs in this guard: lowercase `WSA_label`/`ACA_label` tokens never matched production `WSA_LABEL`/`ACA_LABEL`, and the scan covered only `broker/components/` + `broker/core/`. Both fixed; the ~25 leaks that surfaced were frozen in `_ALLOWLIST_PATTERNS`, triaged FP (docstring/comment) or KNOWN-DEBT (real leak). Phase 6H (DomainPack v2) and Phase 6I closed **every** real-code KNOWN-DEBT entry — the allowlist now holds only docstring/comment false positives; no generic `broker/` file carries a live domain-token leak.
- Code review: any new feature in `broker/` must pass the domain-token check.

### Known current state (updated 2026-05-22 by Phase 6J)

**Phase 6A landed (deprecation-warn or fixed)**:
- `broker/components/governance/registry.py` — `_default_skill` tracked explicitly via `_default_skill_explicit`. Phase 6J-C tightened this to fail-fast: `get_default_skill()` now raises `ValueError` if no YAML / `set_default_skill()` configured it (the build-time `has_explicit_default_skill()` check fires first on every experiment path, so well-configured domains never hit the raise).
- `broker/components/governance/retriever.py:23` — was `["do_nothing"]`; now empty list with one-time warning if instantiated without `global_skills`. Production path unaffected (broker engine wires `global_skills` from `agent_types_config.get_global_skills`).
- `broker/core/experiment_runner.py` (6 cache-fallback sites) — reads `self.broker.skill_registry.get_default_skill()`. Irrigation cache misses fall back to `maintain_demand` instead of `do_nothing`.

**Closed by Phase 6H DomainPack v2** (2026-05-21..22):
- `broker/components/social/perception.py` — strip-list field-name policy moved to `DomainPack.perception_field_policy()`; the flood metric list (`insurance_penetration_rate`, `elevation_penetration_rate`, `relocation_rate`, `neighbors_*`) now lives in `examples/governed_flood/adapters/flood_perception.py`.
- `broker/components/cognitive/reflection.py` — agent-status text generator + flood importance fallback + batch-traits block fully de-flooded; replaced by `DomainPack.reflection_status_text() / .reflection_questions() / .reflection_trait_labels()` (Item 9). `AgentReflectionContext` flood fields removed.
- `broker/components/prompt_templates/memory_templates.py` — flood-specific content extracted to `broker/domains/water/flood_memory_templates.py`; the original file is retained as a generic `MemoryTemplate` dataclass stub with a backward-compat shim. Flood-specific templates are injected via `FloodMemoryTemplateProvider` (Phase 6B-2).

**Closed by Phase 6I** (2026-05-22): agent_initializer / unified-context-builder field-extraction leak — position field-write uses a generic `enricher.profile_field_map` (6I-B); InteractionHub vocabulary is caller-supplied via `broker.domains.water.interaction_specs` (6I-C); `create_flood_observables` relocated to `broker/domains/water/observables.py` (6I-D); `ImpactEventGenerator` mitigation field + event labels are config (6I-E); `unified_context_builder` core_state keys are domain-neutral (6I-F).

**Closed by Phase 6J** (2026-05-22):
- **6J-A** — soft-default-to-PMT eliminated. `FrameworkType.GENERIC` is a standalone domain-neutral scale (not an alias to PMT); `UniversalContext.framework` defaults to GENERIC; `_get_framework_for_type` no longer silently infers a framework from agent-type name substrings. New behavioural guard `TestNoSilentDomainDefault`.
- **6J-B** — `ma_manager.py` event dispatch de-flooded: removed unreachable `try/except ImportError` flood fallback; `get_agent_impact` flood event-type chain replaced by `DomainPack.agent_impact_handlers()` hook.
- **Closed 2026-11-26**: `broker/components/governance/domain_validator_dispatch.py (build_domain_validators)` previously carried a `except ImportError` fallback hardcoding flood-specific extreme actions and `"pmt"` framework. Replaced with a domain-neutral warning + empty `extreme` / `""` framework fallback; pinned by `broker/tests/test_dispatcher_cascade_defense.py (TestRegistryImportFailureFallback)`.
- **6J-C** — domain-bias defaults converted to fail-fast or domain-housed (8 sites). `SkillRegistry.get_default_skill()` raises if unconfigured; `unified_adapter.py` parse-failure fallback raises if `parsing.default_skill` absent; `agent_initializer.py` requires `config["domain"]`; `create_default_registry()` raises (water content relocated to `broker/domains/water/agent_type_defaults.py`); `PhaseOrchestrator` (later removed in unused-module cleanup) defaulted to generic 3-phase layout; `AGENT_SOCIAL_SPECS` starts empty (flood specs relocated to `broker/domains/water/social_specs.py`); `PriorityResolution.type_priorities` defaults to `{}`; artifact routing maps start empty (flood mappings registered by `examples/multi_agent/flood/protocols/artifacts.py`); `TypeValidator` requires an explicit registry.
- **6J-D** — `validator_bundles.py` reverse-import removed. `_ensure_irrigation_registered` / `_ensure_flood_registered` (which lazy-imported from `examples/*/validators`) deleted; each example package's `__init__.py` now imports its `.validators` submodule on package import, and each flood entrypoint adds a top-level `import examples.governed_flood`. The hardened `test_water_domain_exposes_validator_builder` asserts populated `_builtin_checks` so the new path cannot vacuously pass. The `TA_KEYWORDS` / `CA_KEYWORDS` flood-PMT keyword dicts also relocated from generic `broker/validators/posthoc/keyword_classifier.py` to `broker/domains/water/posthoc_keywords.py`; the generic classifier supports a Tier-1/1.5-only mode when no keywords are supplied.
- **6J-E** — `_DOMAIN_TOKENS` widened with 12 new tokens (`flood_occurred` / `flood_event` / `flood_depth_m` + flood / drought / irrigation infrastructure + skill identifiers `NFIP` / `FEMA` / `PRB` / `SFHA` / `CRSS` / `shortage_tier` / `drought_index` / `buyout` / `buyout_program`). 5 leak sites triaged: `simulation_protocols.py` docstring example de-flooded; `broker/agents/base.py` + `broker/components/context/providers.py` allowlisted as FP (only docstring "Literature:" references); the flood event generator (relocated in 6K-B to `broker/domains/water/event_generators/flood.py`) + `broker/components/memory/initial_loader.py` + `broker/components/memory/policy_classifier.py` + `broker/components/memory/universal.py` allowlisted as TECH-DEBT(6K) — the memory subsystem and the flood-specific hazard generator need a DomainPack plugin pass.

**Closed by Phase 6K** (2026-05-22) — the inner-layer domain coupling that Phase 6J's outer-boundary cleanup explicitly deferred:
- **6K-A** — memory subsystem → single new `DomainPack.memory_policy()` hook returning a `MemoryPolicyBundle` (category_rules + external_event_whitelist + stimulus_key + default_content_type). `policy_classifier._DEFAULT_RULES` no longer carries the 5 flood/insurance category keys; `initial_loader.py` no longer hardcodes the `("flood_experience", "flood_event", "damage")` whitelist; `universal.py` no longer falls back to `stimulus_key="flood_depth_m"` (fail-loud `ValueError` instead, plus a per-domain bundle lookup). `PolicyFilteredMemoryEngine` gains a `domain=` kwarg so runtime writes see the same bundle the seed-time loader does. Three `TECH-DEBT(6K)` allowlist entries closed.
- **6K-B** — the flood event generator was whole-file relocated to `broker/domains/water/event_generators/flood.py` (`R100` rename — verbatim). Two docstring examples in generic broker that referenced `FloodEventGenerator` genericized to "MyHazardEventGenerator" placeholders. Fourth and final `TECH-DEBT(6K)` allowlist entry closed.
- **6K-C** — `ThinkingValidator` 7 hardcoded PMT / Utility / Financial rules relocated to `broker/domains/water/thinking_checks.py` as free functions, registered via a new per-framework `_THINKING_CHECKS_BY_FRAMEWORK` registry (populated by `register_thinking_checks(framework, checks)` at domain-import time). Module-level `normalize_label` + `has_rule_for` helpers extracted from instance methods. `ThinkingValidator.validate()` injects `framework` + `_extreme_actions` into context before dispatching so the relocated free functions read them without holding a validator reference. Naturally addresses audit-B P1 items 1-3 (hardcoded PMT label triples + `do_nothing` / `maintain_policy` / `expand_coverage` skill literals + utility label thresholds — all migrated with the rules).
- **6K-D** — audit-B P1 item 11's substantive work (`BUYOUT_OFFER_FRACTION = 0.75` + `premium_escalation_pct > 30` migration) was already done by Phase 6H Item 7 when it relocated `FinancialCostProvider`. Pivoted to a smaller cleanup: tightened the residual NFIP / FEMA `Literature:` docstring references in `broker/agents/base.py` (`Constraint` dataclass) and `broker/components/context/providers.py` (`InsurancePremiumProvider` class) so the 6J-E FP allowlist entries for both files can drop. After 6K-D, `\bNFIP\b` and `\bFEMA\b` appear in generic `broker/` only in the permanently-allowlisted `broker/simulation/environment.py` docstring.

**Closed by Phase 6L** (2026-05-23) — the "knobs" effort the Phase 6K plan deferred. Every audit-B P1 magic-constant tuning surface now has a YAML override path + a `DomainPack` hook, all wired via the canonical 4-tier precedence stack established by Phase 6H Item 3 (defaults → `DomainPack` → shared YAML → global YAML). Defaults are byte-identical to the pre-6L hardcoded literals — no behavioural change unless a caller explicitly overrides.
- **6L-A** — `DriftDetector` thresholds (`entropy_threshold` / `stagnation_threshold` / `collapse_threshold` / `jaccard_stagnation_threshold` / `history_window`) → new `DomainPack.drift_policy()` hook + `AgentTypeConfig.get_drift_config()` accessor. Lowest-risk sub-phase by design: no production caller, validates the template extends cleanly. Audit-B P1 item 5.
- **6L-B** — population-governance thresholds (`CrossAgentValidator` `echo_threshold` / `entropy_threshold` / `deadlock_threshold` + `MajorityCouncilValidator` quorum) → single `DomainPack.population_governance_policy()` hook bundling all four keys + `get_population_governance_config()` accessor. `MajorityCouncilValidator`'s hardcoded `>= 0.5` quorum literal extracted to a `quorum_threshold: float = 0.5` constructor kwarg; comparison reads `self.quorum_threshold`. `run_unified_experiment.py` wired at the `CrossAgentValidator` construction site. Audit-B P1 items 9 + 10.
- **6L-C** — `PolicyEventGenerator` severity-tier cutoffs (`severe` / `moderate` / `minor`, formerly hardcoded `0.20` / `0.10` / `0.05` literals inside `_determine_severity`) → extracted to `PolicyEventConfig.severity_tiers` dict via `field(default_factory=_default_severity_tiers)` + new `DomainPack.policy_event_tiers()` hook + `get_policy_event_tiers_config()` accessor. Accessor enforces non-negative + monotonic (`severe >= moderate >= minor`) at config-load time so a malformed override fails loud. Audit-B P1 item 12.
- **6L-D** — cognitive hot-path knobs. `MemoryBridge` resolution importance (`approved=0.6` / `denied=0.75`) → relocated to module-level `_DEFAULT_RESOLUTION_IMPORTANCE` dict + `MemoryBridge.__init__(importance_policy=...)` kwarg + `DomainPack.bridge_importance_policy()` hook + `get_bridge_importance_config()` accessor; the "denials more memorable" asymmetry is preserved with an inline doc + an accessor guard that rejects `denied < approved` at config-load time. `MultiAgentHooks` + `run_unified_experiment.py` threaded so YAML overrides reach the live MA-flood MemoryBridge. Reflection knobs (`base_importance`, `triggers.institutional_threshold` / `triggers.importance_boost`) ride the existing `get_reflection_config()` YAML pass-through — cognitive knobs stay YAML-only per Phase 6L plan (no DomainPack hook for reflection); `base_importance` is declare-only with a docstring deferral note (end-to-end wiring lands when a non-default value is genuinely needed). Audit-B P1 items 6 + 7 + 8.
- All four sub-phases verified by `pytest broker/ tests/` net-zero regression (5 pre-existing failures unchanged across the chain). Real-model `governed_flood` smoke run for 6L-D (cognitive hot path): 46 governance rule violations, within the natural variance band (46-55) seen across 6K-A / 6K-B / 6K-C smokes.

**Closed by Phase 6N-E** (2026-05-24) — YAML condition-dict shape mismatch where thinking_rules copied the verbose `RuleCondition`-flavoured shape `{ type: construct, field: X, operator: "in", values: [...] }` from `broker/governance/rule_types.py::RuleCondition`. The production evaluator `AgentValidator._run_rule_set` at `broker/validators/agent/agent_validator.py` previously read `cond.get("construct")` only; irrigation, governed_flood, single_agent flood, and multi_agent flood all use the canonical short shape `{ construct: X, values: [...] }`.
- **Phase 6N-E-1 fixes**:
  - Defensive evaluator at `broker/validators/agent/agent_validator.py`: `construct_name = cond.get("construct") or cond.get("field")`. Backward-compatible — both shapes now work.
  - `.claude/skills/wagf-domain-builder/references/edit_pass_checklist.md` + `docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md`: condition examples updated to canonical shape with explanatory comment about why.
  - 3 regression tests at `broker/tests/test_agent_validator_thinking.py`: pin the production `AgentValidator.validate_thinking()` end-to-end fire path with both canonical and legacy shapes.
- **Misleading Phase 6N-D-1 framing corrected**: that phase claimed "9 WARNING+blocked_skills rules silently block in irrigation/flood" based on the supposed `ThinkingValidator._validate_yaml_rules` ignoring `level`. But ThinkingValidator was always the dead-code path (production uses AgentValidator); AgentValidator's `_run_rule_set` already handled `level` correctly. The 0 fires seen in the audit data was real but its cause was the model never emitting matching construct combinations, NOT silent blocking.

**Closed by Phase 6N-D** (2026-05-24) — four broker-side bugs surfaced by code review and a data audit:
- **6N-D-1** — `ThinkingValidator._validate_yaml_rules` hardcoded `valid=False` regardless of `rule.level`. Multi-condition WARNING rules with `blocked_skills` therefore silently block-and-retried like ERROR rules. Fixed at `broker/validators/governance/thinking_validator.py`: reads `rule.level`, sets `valid=not is_error`, routes `rule_message` to `errors[]`/`warnings[]` per level, records level in metadata. A static audit of existing irrigation and flood audit rows found **0 fires** of any WARNING+blocked_skills rule — so the fix has zero impact on IBR/EHE; the 9 WARNING+blocked_skills rules across 4 domains were never triggering their conditions. Three regression tests at `broker/tests/test_thinking_validator_level.py` pin the level-respecting contract.
- **6N-D-2** — `RuleCondition._get_value_from_context` returned raw `reasoning[field]` without case normalisation for `construct`-type conditions. Practically OK today because Phase 6N-B's upstream `unified_adapter.py` `.upper()` already canonicalises captures, but fragile to any caller bypassing the unified adapter (test fixtures, direct LLM injection, third-party tooling). Fixed at `broker/governance/rule_types.py` by adding defensive `.upper().strip()` for string values; numeric and `None` values pass through unchanged (preserves `>` / `<` operator semantics). Eight parametrised tests at `broker/tests/test_rule_condition_normalization.py`.
- **6N-D-3** — `rules_<category>_hit` count columns showed 0 in older irrigation audit CSVs even though `failed_rules` had real rule fires. Root cause: that audit data was generated before the fix that wires `rule_breakdown` into the audit trace (`_safe_rule_breakdown` at `broker/core/_audit_helpers.py`). Production code is correct; this sub-phase adds 6 regression tests at `broker/tests/test_rule_breakdown_audit.py` so the fix can't be silently undone. IBR/EHE pipelines read `proposed_skill` / `final_skill` / `status` / `wsa_label` (NOT these aggregate count columns), so the all-zero artefact has no impact on them.
- **6N-D-4** — `unified_adapter.py` free-text fallback CONSTRUCT EXTRACTION over-matched the regex `\b(VL|L|M|H|VH)\b` against contraction letters: `\b` matches between an apostrophe and `m` inside `I-apostrophe-m`, so the bare `m` got captured as a LABEL. Fixed by adding a whitelist filter immediately after the regex capture: reject any `temp_val` whose upper-cased form is not in `{VL, L, M, H, VH}`. 20 regression tests at `broker/tests/test_unified_adapter_label_overmatch.py` (grep-contract per Phase 6N-B precedent + parametrised admission logic + regex-still-overmatches root-cause documentation).

**Closed by Phase 6N-C** (2026-05-24) — a documentation-rot finding where the `wagf-domain-builder` skill and `HOW_TO_ADD_A_NEW_DOMAIN.md` taught a dead `rules:` key instead of `thinking_rules:` / `coherence_rules:` recognised by `broker/utils/agent_config.py::get_thinking_rules()`.
- **6N-C-2** — root cause propagation audit + fix. Five doc-files corrected: `.claude/skills/wagf-domain-builder/SKILL.md`, `.claude/skills/wagf-domain-builder/references/cognitive_framework_chooser.md`, `.claude/skills/wagf-domain-builder/references/edit_pass_checklist.md` (2 spots), `docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md` (2 spots).

Audit verdict — repo-wide grep for bare `rules:` returns zero matches outside legitimate `*_rules:` keys (`thinking_rules`, `coherence_rules`, `business_rules`, `temporal_rules`, `identity_rules` in archive). Water-domain YAMLs (irrigation, single-agent flood, governed_flood, multi-agent flood) were ALL using `thinking_rules:` correctly already.

**Closed by Phase 6N-B** (2026-05-23) — two broker-side bugs surfaced during non-water smoke iterations:
- **6N-B-1** — `BaseAgentContextBuilder.format_prompt` did not inject the YAML-defined `{response_format}` JSON schema into prompts. Only `TieredContextBuilder` (used when an `InteractionHub` is wired) did. Fixed by lifting the same try/except injection block from `TieredContextBuilder.format_prompt` into `BaseAgentContextBuilder.format_prompt`, so the inheritance hierarchy now handles both paths.
- **6N-B-2** — the construct-LABEL regex extractor at `broker/utils/parsing/unified_adapter.py` matched case-insensitively via `re.IGNORECASE` but `match.group(1)` preserved whatever case the LLM emitted. Fixed by calling `.upper()` on the captured group for LABEL constructs — the ordinal alphabet (VL/L/M/H/VH) is canonical uppercase by contract.

Test coverage: `broker/tests/test_context_builder_response_format.py` carries three regression tests — `test_base_context_builder_injects_response_format` (Bug 1), `test_label_capture_normalized_to_uppercase` (Bug 2 inline regex), and `test_label_capture_no_lowercase_leak_documented` (Bug 2 grep-based contract).

**Closed by Phase 6N** (2026-05-23) — the audit-writer leak surfaced during the Phase 6M+README review round. `broker/components/analytics/audit.py` §6 (social-context CSV block) used to hardcode `elevated_neighbors` / `relocated_neighbors` as dict-key reads when emitting `social_elevated_neighbors` / `social_relocated_neighbors` columns — flood-domain skill names baked into a generic audit writer. Two tokens (`elevated_neighbors` + `relocated_neighbors`) were missing from `_DOMAIN_TOKENS`, so the I5 guard never caught the leak; the existing `social_elevated_neighbors` / `social_relocated_neighbors` column names were even priority-listed in `audit.py`'s `compute_csv_fieldnames`. The README review was about to claim "enforced by `TestDomainGenericity`" without disclosing this gap.
- **6N-A** — `audit.py` §6 migrated to a dynamic `social_<key>` pass-through (`for vkey, vval in visible.items(): row[f"social_{vkey}"] = vval`); the hardcoded column names removed from `priority_keys`. The visible-actions loop runs AFTER the broker-owned writes for `social_gossip_count` / `social_neighbor_count` / `social_network_density` so a domain that collides on those key names cannot silently overwrite them. The `else`-branch placeholders that wrote `0` for the two specific flood columns also dropped (now only `social_gossip_count` + `social_neighbor_count` + `social_network_density` get unconditional defaults, since those are the three columns the writer truly owns domain-independently; flood-style columns now simply don't appear in rows where `social_audit` is absent). The `_DOMAIN_TOKENS` guard widened with `elevated_neighbors` + `relocated_neighbors` (count 23 → 25). `TestDormantFieldPolicy._AUDIT_AGGREGATE_KEYS["social_audit"]` updated to drop the two flood column names from the documented column list (they're domain-dynamic now). Downstream CSV schema is byte-identical for any domain whose social context provider still supplies the same dict keys on populated rows — flood reproduces flood columns, and non-flood domains emit their own `social_*` keys.

**Closed by Phase 6M** (2026-05-23) — the "PMT schema extraction" item the Phase 6L plan deferred. A fresh Phase 6M investigation (three Explore agents) inverted the original risk profile: the Pydantic class targeted for hierarchy refactor was dead code, and the response-format builder was already YAML-driven. So the actual change shrank to a surgical cleanup, not a hierarchy refactor.
- **6M-A** — `broker/interfaces/schemas.py` `ReasoningSchema` (PMT `threat_appraisal` / `coping_appraisal` Pydantic fields) deleted as dead code (Phase 6M Explore: 0 imports, 0 instantiations, 0 type annotations across `broker/`, `examples/`, `tests/`). Reasoning payloads flow through the construct-agnostic `SkillProposalSchema.reasoning: Dict[str, Any]` field (its `description` simultaneously de-PMTed to `"Construct appraisals (domain-defined keys)"`); response-format builder reads construct names from YAML. `threat_appraisal` + `coping_appraisal` added to the I5 `_DOMAIN_TOKENS` guard (count 21 → 23). Three tail mentions in generic `broker/` FP-allowlisted with per-entry justifications: `broker/components/response_format.py` (docstring `Usage:` + construct-mapping examples), `broker/interfaces/schemas.py` (deletion-marker comment), `broker/validators/posthoc/unified_rh.py` (backwards-compat `ta_col`/`ca_col` defaults retained with a docstring caveat; the existing column-existence guard is the safety net — a non-PMT caller with no matching columns drops cleanly to the `"M"` mid-scale sentinel rather than misclassifying).

**Deferred** (deliberate scoping decisions carried over from Phase 6K):
- **Skill-name docstring cleanup** — `elevate_house` / `buy_insurance` / `relocate` / `maintain_demand` appear in many generic broker docstrings and protocol examples as grounded examples. Phase 6J-E Explore verified ZERO live code references for these four tokens. Keeping the examples aids readability; the I5 guard intentionally does NOT enforce these tokens.

---

## Invariant 6 — Run-integrity provenance contract

### Contract

A run's `config_snapshot.yaml` records the CONFIG that was *requested*; it does
not record what the framework actually *instantiated* at runtime. Those can
diverge silently. Every run therefore MUST also emit a `run_integrity.json` side
artifact that records the runtime instantiation truth — which memory engine class
was actually wired, whether the reflection engine exists, and how many reflection
entries were produced — and MUST flag (never abort) when the runtime contradicts
the config.

### Rules

1. The single source of truth is `broker/core/run_integrity.py::record_run_integrity`.
   Every run entry point (single-agent `run_flood.py`, `ExperimentRunner.finalize`)
   calls it; new run paths MUST call it too.
2. It is **record-and-FLAG, never raise**. `run_integrity.json` is a side artifact
   and MUST NOT touch the byte-locked simulation outputs (`simulation_log.csv` /
   `*_audit.csv`). Aborting a long real-LLM run because a *log file* looked short
   would be worse than the defect. A `humancentric` memory engine with zero
   reflection entries sets `integrity_ok=false` and prints a loud warning; it does
   not stop the run.
3. The recorded contract MUST include at minimum: `memory_engine_type` and/or
   `memory_engine_class`, `reflection_log_entries`, `governance_mode`, `seed`, and
   `integrity_ok`. `ExperimentRunner` additionally embeds the same dict in
   `reproducibility_manifest.json` under `run_integrity`.
4. Reflection parity is asserted whenever the memory engine is humancentric — by the
   explicit `memory_engine_type` string (run_flood) or inferred from the instantiated
   engine class (ExperimentRunner). Non-humancentric engines record their class but
   never false-flag. The `reflection_engine` object, when passed, is recorded as
   `reflection_engine_wired` for transparency but does not gate the expectation.

### Detection / enforcement

- `broker/tests/test_framework_invariants.py::TestRunIntegrityContract` — asserts the
  key properties: `record_run_integrity` writes only `run_integrity.json` (no
  byte-locked output touched); flags the `humancentric`-but-no-reflection mismatch with
  `integrity_ok=false` on BOTH the explicit-type path (run_flood passes
  `memory_engine_type`) and the inferred-class path (ExperimentRunner passes the engine
  object, class name → type); never raises (including a non-serializable `extra` and an
  unwritable output dir); and does not false-flag a non-humancentric engine.
- `python -m broker.tools.check_run_integrity <run_dir> [...]` — generic CI / operator
  checker; exits 1 on any `integrity_ok=false`.

### Known current state (added 2026-05-30)

Motivated by the 2026-05-30 reflection-missing data-defect audit: a no-validator
flood batch ran with `memory_engine_type='humancentric'` in config but the reflection
engine stayed `None`, so reflection never ran. `config_snapshot.yaml` looked correct;
the runtime silently diverged; the gov-vs-noval comparison gained a reflection
confound that no artifact surfaced (18 runs quarantined, headline P0 re-run scheduled).
The single-agent `run_flood.py` stopgap guardrail (added the same day) is now absorbed
into `record_run_integrity`; `ExperimentRunner` was extended in the same change so the
irrigation / multi-agent path records its runtime memory engine class too (the silent
`WindowMemoryEngine` fallback in `ExperimentRunner.__init__` is the analogous trap).
Byte-identity verified: `run_integrity.json` is a pure side artifact; the frozen cases'
mock-LLM CSV output is unchanged.

---

## Invariant 7 — Governance corrects the current decision and leaves no trace

### Contract

Given the same executed action and the same world outcome, everything an agent
later remembers, reflects on or is shown MUST be the same whether or not
governance stepped in. Rules correct the decision being made now; they do not
teach the agent that it was corrected.

### Rules

1. Governance MAY touch one thing the agent reads: the retry prompt inside the
   decision being made now (`broker/core/_retry_loop.py`; the retry prompt is a
   local value, built fresh from the base prompt plus the validator reports).
   Block reasons, rule names and the list of allowed actions go there.
2. Governance MAY decide which action executes: the approved answer after a retry,
   or the default when retries run out.
3. Governance MUST NOT change anything else the agent meets later:
   memory records (text and every metadata value: importance, emotion, routine
   mark, type); reflection input, a reflection's importance and what triggers a
   reflection; retrieval order and which records are recalled; the first-attempt
   prompt of any later period; what other agents see of this agent (gossip,
   visible actions, social feeds); what a coupled external model receives beyond
   the executed action itself.
4. The executed action and its world outcome DO carry forward. That is the
   correction working, not a trace.
5. Governance text and governance-derived values are: the fact that a proposal was
   rejected, retried or replaced by a default; the rejected proposal (skill and
   parameters); rule ids, rule messages and rule labels attached to an outcome;
   retry-prompt content; any value computed from these (for example a fallback
   flag, or importance or a routine mark that reads it). A default applied because
   no answer could be read is an intervention too: the framework chose the action,
   not the agent.
6. A physical or institutional rule that is part of the world, and is shown the
   same way whether or not governance is on, is world text, not governance text.
7. Everything about an intervention still lives in the audit CSV and the raw
   traces, for the researcher. The agent never reads them.

### Detection / enforcement

- `memory.rejection_line_style: executed` (agent type's memory block) is the
  runner's no-trace style. `ExperimentRunner._apply_state_changes` then writes one
  line form for every row — approved, approved after a retry, default after a
  rejection, default after an unreadable answer: `Year N: Action carried out: X.`,
  plus ` (number V)` when the action that ran carried a number. On a rejected row
  it puts none of `was_fallback`, `proposed_skill`, `blocking_rules` on
  `agent._last_action_context`, so the context has the same keys as an approved
  row with the same executed skill. Memory metadata comes from the executed skill
  only (`skill_emotion_metadata`). The simulation's own
  `execution_result.action_context` is still merged into the context unfiltered:
  it is world output, so a simulation must not put governance facts there.
- `broker/tests/test_framework_invariants.py::TestGovernanceLeavesNoTrace` — an
  approved row and a default row (after a rejection, and after an unreadable
  answer) with the same executed skill give the same memory line, metadata and
  context keys. The line records the number that ran.

### Current implementation

- Every runner uses `executed`. The flood runner filters its immediate
  decision line with `DecisionFilteredMemoryEngine`. The irrigation variants
  write their own executed-action line and physical outcome. The earlier wording is no longer supported.
- On `broker.run`, every memory write carries an origin. The write gate logs
  each write to `memory_log.jsonl`. The per-type style and counts by origin
  are recorded in `broker_run.json`.
- Twin-run check (2026-11-26): `python -m broker.tools.check_governance_carryover
  <case.yaml>` runs a broker.run case twice with the mock model, once with rules
  blocking and once with every agent proposing the actions that ran (a registered
  replay decider), and compares `memory_log.jsonl`, `reflection_log.jsonl`, each
  decision's first prompt, memory, agent state, environment and social fields, and
  what the world received. It refuses to pass when run A lacks a default row or a
  row approved after a retry (`--require any`: lacks both), or holds no traces, no world
  calls, or a memory log shorter than its memory writes. Tests: `broker/tests/test_check_governance_carryover.py`,
  including a hook that writes "Your proposal was rejected." (it must fail).
- `run_integrity.json` block (2026-11-26): on `python -m broker.run`,
  `record_run_integrity` adds `governance_carryover`
  (`broker/core/run_integrity.py` (`governance_carryover_block`)). It counts, over
  agent types whose style is `executed`, memory writes, reflection inputs and stored
  lessons that hold a rule id or rule message from the run's audit CSV or the
  framework's own rejection phrases, and the decision lines of a year a rule changed
  whose form (action, number and digits masked) no approved year's line has. Any
  count above 0 sets `ok` and `integrity_ok` to false, and
  `python -m broker.tools.check_run_integrity` exits 1 and prints why. A world rule
  shown in the prompt can trip the term counts, so the block is a flag to read; the
  twin run is the proof. Frozen runners do not write the block. Tests:
  `broker/tests/test_broker_run_no_trace.py`.
- `examples/governed_flood/run_experiment.py` names the executed action in its own line. In the
  multi-agent flood traces (156 trace files, 83,510 decisions, scanned 2026-11-26)
  the runner's rejection text never reaches memory or prompts, but a year where the
  default ran leaves no decision line at all (0 of 3,007 next-year memories, against
  16,967 of 67,211 after approved years), so the memory still differs by whether a
  rule stepped in.

---

## Accepted risks — written down, deliberately not built (2026-06 audit)

The 2026-06 audit/validator/hook review triaged every finding into fix / document /
**accepted risk**. This section is the durable record of bucket three: each entry names
a real limitation, why building the "fix" would cost more than the risk, and the
revisit trigger. Treat an entry here as a *decision*, not an oversight — re-opening one
requires new evidence, not re-discovery.

| # | Accepted risk | Why not built | Revisit trigger |
|---|---|---|---|
| AR-1 | A REJECTED proposal's fallback skill executes **unvalidated** (the default skill bypasses the validator stack on the final attempt). | All shipped domain defaults are no-ops (`do_nothing` / `absorb_loss` / `no_action` / `maintain`); re-validating the fallback can deadlock the retry loop when the default itself trips a rule. | Any domain configures a *substantive* (state- or world-mutating) `default_skill`. **TRIGGERED 2026-07-29** — see AR-1a. |
| AR-1a | `global_config.governance.on_retry_exhausted: keep_proposal` executes the agent's **final failed proposal** unvalidated — an action that just failed validation three times, which is substantive by construction. This is the AR-1 trigger, entered deliberately. | The flood study's observable IS the persistent rule-violating choice; overwriting it with a default destroys the datum it exists to measure. Re-validating is meaningless here (the action is known-invalid), and blocking it defeats the purpose. Since 2026-11-25 a kept proposal, under `keep_proposal` or the no-worse-than-default path, runs with its own numbers (for example its `magnitude_pct`), where a default runs with none, and the result reports those numbers. | Default-OFF; opting in is a domain-level assertion that the rules able to block are behavioural-theory rules (violation incoherent but possible), not world-affordance rules (violation impossible). A domain that mixes both must keep `default` or guarantee an independent execution-layer guard. Re-open if a domain enables it with a hard-affordance rule in its blocking set. |
| AR-2 | Coupled-domain REJECTED divergence: a fallback skill that mutates the **world** via `commit_world_delta` would commit without governance. Latent — no shipped coupled domain has a world-mutating default. | Same as AR-1; the guard would be dead code today. | First coupled domain whose `default_skill` reaches `ControlSink.apply` / `commit_world_delta`. **Partly closed 2026-07-29**: `on_retry_exhausted: keep_proposal` is now *refused at config-read time* when `global_config.coupling.enable` is true (`agent_config.get_governance_on_retry_exhausted`), because that combination would commit a rule-violating value to a physical model with no governance — the one thing this framework claims it prevents. The `default_skill` half of AR-2 remains open. |
| AR-3 | `workers > 1` with coupling enabled or env-mutating hooks is **NOT supported** (phase-internal parallel steps may interleave bundle mutations). No builder-time hard error enforces this. | Verification standard is `workers=1` + mock LLM anyway; a hard error would need a reliable "does this config mutate env" predicate that does not exist. | Anyone needing parallel coupled runs; then add the builder-time error, not a lock. |
| AR-4 | Per-attempt retry history is not persisted per-attempt in the CSV (final-attempt projection only; pooled `rules_hit` is the compromise). | A RAM-resident multi-attempt trace buffer multiplies memory for 400-agent × 13-yr runs; JSONL is the eventual home if ever needed. | A research question that needs attempt-level (not pooled) rule sequences. |
| AR-5 | Shadow-mode rule sets are not snapshotted into the reproducibility manifest; `documented_unconstrained_skills` grants a full exemption with only a WARN. | Both are config-visible in `config_snapshot.yaml`; duplicating them into the manifest adds a second source of truth. | A claim that depends on shadow-rule provenance. |
| AR-6 | No generic "parameter governance" validator outside the coupling layer (e.g. bounding numeric skill parameters). | The coupling contract (`VarSpec` range checks) is the right home; a duplicate generic validator would create two divergent bounds registries. | A non-coupled domain with numeric skill parameters that need bounds. |

**Do-NOT-build list** (concurred by all 2026-06 review analysts + the
anti-over-engineering filter): unified rule engine · event-bus hook system ·
per-row pydantic in the audit hot loop · parquet/SQL audit store · cross-run cache
persistence · auto-normalizing rule shapes (lint loudly instead — see
`broker/tools/validate_prompt.py::check_rule_shapes`) · deleting dead CSV columns
(frozen column order is a comparability contract).

---

## Process rules

### Adding a new invariant
1. Draft the contract + rules + enforcement strategy.
2. Add a test to `broker/tests/test_framework_invariants.py`.
3. Run the test against current `main` — it should fail (revealing current state).
4. Fix the violations.
5. Land invariant + test + fixes together in one PR.
6. Update this document's "Known current state" section of the affected invariant.

### Relaxing an invariant
1. Document the use case that justifies relaxation.
2. Add the exception to the relevant allow-list file or mark the code path with an explicit `# noqa: invariant-N` comment with owner and justification.
3. Never silently skip the invariant check.

### Reviewing changes
Every PR that touches `broker/` should have the INVARIANTS.md row of the review template checked. Reviewer verifies no invariant is newly violated.

---

## References

- `broker/tests/test_framework_invariants.py` — executable encoding of these invariants
