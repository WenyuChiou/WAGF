"""
Skill Broker Engine - Main orchestrator for Skill-Governed Architecture.

The Skill Broker retains the three-layer architecture:
  LLM Agent → Governed Broker → Simulation/World

Key changes from Action-based to Skill-based:
- LLM outputs SkillProposal (abstract behavior) instead of action/tool
- Broker validates skills through registry and validators
- Execution happens ONLY through simulation engine (system-only)

MCP Role (if used):
- MCP is ONLY for execution substrate (tool access, sandbox, logging)
- MCP does NOT participate in governance or decision-making
- MCP is NOT exposed to LLM agents

Validator pipeline (six steps):
  1. Schema validation          — AgentValidator schema check + registry schema
  2. Action legality            — AgentValidator + governance/type_validator
  3. Physical feasibility       — domain PHYSICAL checks run via custom_validators, OR (opt-in,
                                  default-OFF) registry dispatch in _run_validators when a config sets
                                  global_config.governance.dispatch_domain_physical (domain_physical_dispatch)
  4. Institutional compliance   — institutional/social/economic validators
                                  (one step, three code labels)
  5. Magnitude plausibility     — numeric bounds, ADVISORY ONLY (execution resamples)
  6. Theory consistency         — thinking_validator + PMT/WSA-ACA built-ins

Retry termination (implemented in _retry_loop.py):
- Up to 3 revision attempts per proposal.
- Early exit when the SAME deterministic rule set blocks consecutive retries.
- On termination, registry default skill executes (maintain_demand for irrigation,
  do_nothing for flood), ensuring simulation advances.

Steps 1-4 and 6 are BINDING (rejection on failure). Step 5 is ADVISORY —
out-of-range magnitudes are corrected at execution time via bounded Gaussian
resampling rather than rejected. The audit trail records advisory flags
alongside binding rejections so reviewers can distinguish the two.
"""
import dataclasses
from typing import Callable, Dict, List, Optional, Any, Tuple
from datetime import datetime

from ..interfaces.skill_types import (
    SkillProposal, SkillDefinition, ApprovedSkill, InterventionReport,
    ExecutionResult, SkillBrokerResult, SkillOutcome, ValidationResult
)
from ..components.governance.registry import SkillRegistry
from ..utils.model_adapter import ModelAdapter
from ..validators import AgentValidator
from ..components.memory.engine import MemoryEngine
from ..components.context.builder import ContextBuilder, BaseAgentContextBuilder
from ..utils.agent_config import (
    GovernanceAuditor, load_agent_config,
    resolve_framework_aware_labels as _resolve_framework_aware_labels,
)
from ..components.analytics.interaction import InteractionHub
from ..components.analytics.audit import AuditWriter
from ..components.governance.retriever import SkillRetriever
from ..utils.logging import logger
from ..utils.llm_safeguard import LLMSafeguardConfig, LLMAbortTracker
from ._retry_loop import RetryMixin
from ._audit_helpers import (
    AuditMixin, _extract_construct_labels, _corrected_status_flag,
)
from ._appraisal_freeze import (
    FROZEN_LABELS_CONTEXT_KEY, construct_label_dict, freeze_first_stated_labels,
    frozen_label_view, is_construct_label_key, stated_construct_labels,
)
from ._advise import ADVISE_DENY as _ADVISE_DENY_IDS, demote
from ._advise_pass import AdviseMixin
from ..governance.rule_modes import assert_told_rules_in_prompt
from ._skill_filtering import (
    SkillFilterMixin,
    assert_rendered_prompt_shows_options,
    option_numbering_flags,
)


def _extract_social_context(context: Any) -> Optional[Dict[str, Any]]:
    """Return a dict social plane from ``context['social_context']`` or ``context['local']['observable_attrs']``."""
    if not isinstance(context, dict):
        return None
    social_ctx = context.get("social_context")
    if isinstance(social_ctx, dict):
        return social_ctx or None
    local = context.get("local")
    if isinstance(local, dict):
        obs = local.get("observable_attrs")
        if isinstance(obs, dict):
            return obs or None
    return None

# projection_default_breach when no feasibility bound judges the default skill.
DEFAULT_NOT_CHECKED = "not_checked"


def _conflicting_keys(flat_state: Dict[str, Any], flat_env: Dict[str, Any]) -> List[str]:
    """Keys the agent state and the world state both carry with DIFFERENT
    values, sorted. A key copied from the world into the agent state under the
    same name (the documented hook pattern) holds the same value and is left
    out: the world value wins either way (R5 walk finding 10). Values that
    cannot be compared count as different."""
    out = []
    for key in set(flat_state) & set(flat_env):
        try:
            same = bool(flat_state[key] == flat_env[key])
        except Exception:  # noqa: BLE001 - e.g. arrays: report rather than guess
            same = False
        if not same:
            out.append(key)
    return sorted(out)


def _reset_uncategorised_rules() -> None:
    """Clear the process-global uncategorised-rule tally for a new run.

    Imported lazily for the same reason ``_safe_rule_breakdown`` imports
    ``get_rule_breakdown`` lazily: the governance package imports core types, so
    a module-level import here would close a startup import cycle.

    Failure is caught because a side-artifact tally must never stop an engine
    from being built — but it is reported at WARNING, not swallowed: the
    consequence is a `rules_uncategorised_*` block in ``run_integrity.json``
    carrying a PREVIOUS run's rule ids alongside this one's, which is precisely
    the kind of plausible-but-wrong number that must not leak across runs.
    """
    try:
        from ..validators.governance import reset_uncategorised_rules

        reset_uncategorised_rules()
    except Exception as exc:  # pragma: no cover - governance import is present
        logger.warning(
            "[Audit] could not reset the uncategorised-rule tally (%s: %s); "
            "run_integrity.json's rules_uncategorised_* may include rule ids "
            "from an earlier run in this process.",
            type(exc).__name__, exc,
        )


def parameters_from_proposal(skill_proposal) -> Dict[str, Any]:
    """The ``ApprovedSkill.parameters`` dict a proposal becomes on approval.

    One definition for ``_build_approved_skill`` and for the coupling projection
    check (``broker/coupling/projection_check.py``), which asks "what would
    happen if this ran?" before the proposal is approved.
    """
    _params: Dict[str, Any] = {}
    # Multi-field setpoints flow into ApprovedSkill.parameters so the
    # already-N-capable commit_world_delta consumes them. Applied FIRST; the
    # legacy magnitude_pct/magnitude_fallback are set LAST so the legacy scalar
    # still wins those keys (backward path). Frozen domains: parameters=={} ->
    # this update is a no-op -> _params stays byte-identical.
    if skill_proposal and skill_proposal.parameters:
        _params.update(skill_proposal.parameters)
    if skill_proposal and skill_proposal.magnitude_pct is not None:
        _params["magnitude_pct"] = skill_proposal.magnitude_pct
        _params["magnitude_fallback"] = skill_proposal.magnitude_fallback
    return _params


class SkillBrokerEngine(RetryMixin, AdviseMixin, AuditMixin, SkillFilterMixin):
    """
    Skill-Governed Broker Engine.
    
    The Broker MUST:
    - Build bounded context (READ-ONLY)
    - Parse LLM output via ModelAdapter → SkillProposal
    - Validate skills through registry + validators
    - Produce ApprovedSkill (NOT execute directly)
    - Route to simulation engine for execution (SYSTEM-ONLY)
    - Write complete audit traces
    
    The Broker MUST NOT:
    - Make decisions (LLM does this)
    - Mutate state directly (Simulation does this)
    - Execute skills (Simulation does this)
    """
    
    def __init__(
        self,
        skill_registry: SkillRegistry,
        model_adapter: ModelAdapter,
        validators: List[AgentValidator],
        simulation_engine: Any,
        context_builder: Any,
        config: Optional[Any] = None,
        skill_retriever: Optional[SkillRetriever] = None,
        audit_writer: Optional[Any] = None,
        max_retries: int = 3,
        log_prompt: bool = False,
        custom_validators: Optional[List[Callable]] = None, # New parameter
        # opt-in registry PHYSICAL dispatch: a domain string (all agent types)
        # or an {agent_type: domain} mapping (per-agent-type routing, Wave 3)
        domain_physical_dispatch: Optional[Any] = None,
    ):
        self.skill_registry = skill_registry
        self.model_adapter = model_adapter
        self.validators = validators
        self.simulation_engine = simulation_engine
        self.context_builder = context_builder
        self.config = config or load_agent_config()
        from broker.utils.agent_config import AgentTypeConfig
        if isinstance(self.config, AgentTypeConfig):
            self.config.warn_unknown_blocked_skills(self.skill_registry)
            self.config.check_rule_modes_for_run(self.skill_registry)
        # rule_modes: None (no such setting) adds no audit column.
        self._unenforced_rule_ids = (
            self.config._unenforced_rule_ids()
            if isinstance(self.config, AgentTypeConfig) and self.config.get_governance_rule_modes()
            else None
        )
        self.custom_validators = custom_validators or [] # Store custom validators
        # Opt-in (default None/OFF): when set, _run_validators also dispatches the
        # named domain's registry PHYSICAL checks. Keeps the registry physical path
        # usable in the simple ExperimentBuilder path without changing any frozen
        # domain (which leaves this None). See AgentTypeConfig.get_governance_physical_dispatch.
        self.domain_physical_dispatch = domain_physical_dispatch
        
        if skill_retriever:
            self.skill_retriever = skill_retriever
        else:
            global_skills = self.config.get_global_skills("default")
            full_disclosure = self.config.get_full_disclosure_agent_types()
            # top_n / min_score resolved from
            # DomainPack.retrieval_policy() + YAML governance.retrieval,
            # falling back to framework defaults (top_n=3, min_score=0.05).
            retrieval_cfg = self.config.get_retrieval_config()
            self.skill_retriever = SkillRetriever(
                top_n=retrieval_cfg.get("top_n", 3),
                min_score=retrieval_cfg.get("min_score", 0.05),
                global_skills=global_skills,
                full_disclosure_agent_types=full_disclosure
            )
            
        # Reset the parsing-flag warn-once set per engine. The set
        # exists so a raising or non-bool `get_parsing_strict_layers` is
        # reported once instead of once per decision; without this reset a
        # SECOND run in the same process (a batch loop, a test session) is told
        # nothing at all, and "the flag silently read OFF" is exactly the
        # failure the warning exists to surface. Import is local and guarded:
        # a caller may have swapped in an adapter module that does not define
        # it, and an engine must not fail to construct over a log-dedup set.
        # The sibling `_audit_helpers._FLAG_WARNED` has the identical
        # per-process dedup shape and the identical reason to reset here, so
        # it rides the same try block.
        try:
            from ..utils.parsing.unified_adapter import _PARSING_FLAG_WARNED
            _PARSING_FLAG_WARNED.clear()
            from ._audit_helpers import _FLAG_WARNED
            _FLAG_WARNED.clear()
        except ImportError:  # pragma: no cover - defensive
            pass

        self.audit_writer = audit_writer
        self.max_retries = max_retries if max_retries != 3 else self.config.get_governance_retries(max_retries)
        self.max_reports = self.config.get_governance_max_reports()
        self.log_prompt = log_prompt

        # P0-1c: resolve the ADVISE arm spec ONCE into immutable instance state.
        # getattr-guarded because tests and alternate config objects predate these
        # getters (same defensive idiom as the audit flags). Never written to during
        # process_step -- the engine is shared across a ThreadPoolExecutor.
        _get_advise = getattr(self.config, "get_governance_advise", None)
        _spec = _get_advise() if callable(_get_advise) else None
        # Coerced, not trusted: a MagicMock config returns a truthy Mock here, and a
        # Mock supports __getitem__, so `_spec["mode"]` would yield another Mock that
        # compares False against every mode string -- silently taking a branch nobody
        # chose. Only a genuine dict with a known mode counts as configured.
        _VALID_MODES = ("off", "advise", "placebo", "resample", "wrapper")
        if isinstance(_spec, dict) and _spec.get("mode") in _VALID_MODES:
            self._advise_spec = _spec
            self._advise_mode = _spec["mode"]
        else:
            self._advise_spec = None
            self._advise_mode = "off"
        # Belt-and-braces against the control-arm footgun: the config getter already
        # forces rule_ids=[] when mode="off", and this re-asserts it here so a
        # hand-built spec (tests, programmatic callers) cannot demote rules in a
        # mode that never issues the advisory call -- which would silently strip
        # enforcement while telling the model nothing.
        self._advise_rule_ids = (
            frozenset(self._advise_spec["rule_ids"])
            if (self._advise_spec and self._advise_mode != "off") else frozenset()
        )
        # `bool(MagicMock())` is True, so a bare-Mock config would silently switch
        # per-decision call counting on. Require a real bool.
        _get_acols = getattr(self.config, "get_audit_advise_columns", None)
        _acols = _get_acols() if callable(_get_acols) else False
        self._count_llm_calls = _acols if isinstance(_acols, bool) else False
        # Retry-exhaustion policy (model-builder choice; see the getter's docstring).
        # COERCED to a known string rather than stored raw: tests build this engine
        # with MagicMock configs, and a Mock is truthy and compares unequal to any
        # string, so an unrecognised value must degrade to "default" here and every
        # branch below must test POSITIVELY for "keep_proposal".
        _get_ore = getattr(self.config, "get_governance_on_retry_exhausted", None)
        _ore = _get_ore() if callable(_get_ore) else "default"
        self._on_retry_exhausted = _ore if _ore in ("default", "keep_proposal") else "default"
        # The SOFT-RULE channel (off | record | feedback). Distinct from
        # `_advise_mode` above, which is the arm spec that DEMOTES rules
        # authored as ERROR. This one governs rules already authored as WARNING.
        # Coerced to a known string for the same MagicMock reason as the rest.
        _get_soft = getattr(self.config, "get_governance_advise_mode", None)
        _soft = _get_soft() if callable(_get_soft) else "off"
        self._soft_advise_mode = _soft if _soft in ("off", "record", "feedback") else "off"
        # Red-team objection 3: the RETRY-FEEDBACK ablation (full | placebo |
        # silent, default full). Governs ONLY the LLM-facing text of the
        # BLOCKING governance retry loop (`RetryMixin._governance_retry_loop`)
        # -- the validator still decides WHEN a proposal is rejected (same
        # rules, same schedule, same `on_retry_exhausted` fallback); under
        # "placebo" the retry prompt is the adapter's wrapper-only rendering
        # (header + closer + original prompt, no rules block --
        # `format_intervention_prompt(..., include_reports=False)`, opus W1
        # design), isolating "the model got another attempt with the same
        # governance framing" from "the model was told a specific rule".
        # Under "silent" the retry prompt is the ORIGINAL prompt, byte for
        # byte, on every attempt -- no header, no closer, no framing at all --
        # a strictly more content-free control than "placebo".
        # Distinct from `_advise_mode` / `_soft_advise_mode` above, which
        # govern the separate NON-BLOCKING advisory channel and share no
        # state with this one, including their OWN, differently-mechanised
        # `mode="placebo"` (same-shape reports, placebo text) which this is
        # not. Coerced to a known string for the same MagicMock reason as the
        # rest.
        # Feasible-set line on every ERROR retry (default OFF). Coerced to a
        # real bool for the same MagicMock reason as the rest: bool(Mock()) is
        # True and would switch probing on in every mocked test.
        _get_fsf = getattr(self.config, "get_governance_feasible_set_feedback", None)
        _fsf = _get_fsf() if callable(_get_fsf) else False
        self._feasible_set_feedback = _fsf if isinstance(_fsf, bool) else False
        # Resolved here (config-getter coercion for the same MagicMock reason
        # as the rest of __init__), then applied through set_retry_feedback_mode
        # below so construction and a later CLI override (run_flood.py /
        # run_experiment.py's --retry-feedback-mode) go through the SAME path
        # and both get the W2 advisory-conflict check, not just construction.
        _get_rfm = getattr(self.config, "get_governance_retry_feedback_mode", None)
        _rfm = _get_rfm() if callable(_get_rfm) else "full"
        self.set_retry_feedback_mode(
            _rfm if _rfm in ("full", "placebo", "silent") else "full"
        )
        # Appraisal freeze (global_config.governance.appraisal_freeze, default
        # OFF; broker/core/_appraisal_freeze.py). Coerced to a real bool for
        # the same MagicMock reason as the flags above. When on, the decision's
        # construct labels as FIRST STATED are kept in its validation context
        # and _run_validators checks every attempt against them.
        _get_frz = getattr(self.config, "get_governance_appraisal_freeze", None)
        _frz = _get_frz() if callable(_get_frz) else False
        self._appraisal_freeze = _frz if isinstance(_frz, bool) else False
        if self._appraisal_freeze:
            self._assert_freeze_covers_thinking_rules()
        # Registry backstop in retry text (global_config.governance.
        # hide_registry_backstop_reports, default OFF): when on, a retry
        # prompt leaves out the registry backstop results of an attempt that
        # an identity rule already blocked (RetryMixin._retry_report_results).
        _get_hbr = getattr(self.config, "get_governance_hide_registry_backstop_reports", None)
        _hbr = _get_hbr() if callable(_get_hbr) else False
        self._hide_registry_backstop_reports = _hbr if isinstance(_hbr, bool) else False
        # Python checks in governance_summary.json (global_config.governance.
        # summary_counts_python_checks, default OFF): when on, a blocking
        # result that names its rule only by rule_id (no rules_hit) is counted
        # by the auditor too (_summary_rule_ids). Coerced for the same
        # MagicMock reason as the flags above.
        _get_spc = getattr(self.config, "get_governance_summary_counts_python_checks", None)
        _spc = _get_spc() if callable(_get_spc) else False
        self._summary_counts_python_checks = _spc if isinstance(_spc, bool) else False
        # One count per rule per decision in governance_summary.json
        # (global_config.governance.summary_counts_per_decision, default OFF;
        # Finding 4). Same MagicMock coercion.
        _get_spd = getattr(self.config, "get_governance_summary_counts_per_decision", None)
        _spd = _get_spd() if callable(_get_spd) else False
        self._summary_per_decision = _spd if isinstance(_spd, bool) else False
        # Retry-text wording (global_config.governance.plain_action_names and
        # placebo_closer, both default OFF; see their getters in
        # broker/utils/agent_config.py): the blocked action named in plain
        # words, and the closer of a placebo retry. Coerced for the same
        # MagicMock reason as the flags above.
        _get_pan = getattr(self.config, "get_governance_plain_action_names", None)
        _pan = _get_pan() if callable(_get_pan) else False
        self._plain_action_names = _pan if isinstance(_pan, bool) else False
        _get_pcl = getattr(self.config, "get_governance_placebo_closer", None)
        _pcl = _get_pcl() if callable(_get_pcl) else None
        self._placebo_closer = _pcl if isinstance(_pcl, str) else None
        # Per-attempt audit columns (global_config.audit.attempt_columns,
        # default OFF): attempt_labels / attempt_failed_rules /
        # appraisal_relabeled. The advisory channels make extra LLM attempts
        # of their own (they append to attempt_skills in _advise_pass.py)
        # that these columns do not record, so the combination is refused
        # rather than written out of step with attempt_skills.
        _get_acol = getattr(self.config, "get_audit_attempt_columns", None)
        _acol = _get_acol() if callable(_get_acol) else False
        self._attempt_columns = _acol if isinstance(_acol, bool) else False
        if self._attempt_columns and (
                self._advise_mode != "off" or self._soft_advise_mode != "off"):
            raise ValueError(
                "global_config.audit.attempt_columns cannot be combined with "
                f"governance.advise (mode {self._advise_mode!r}) or "
                f"governance.advise_mode ({self._soft_advise_mode!r}): the "
                "advisory call is an extra attempt the per-attempt columns do "
                "not record, so they would fall out of step with "
                "attempt_skills. Turn one of them off."
            )
        # Per-attempt number columns (global_config.audit.
        # attempt_magnitude_columns, default OFF; R5 walk finding 6):
        # initial_magnitude / attempt_magnitudes. Refused with an advisory
        # channel for the same reason as attempt_columns.
        _get_amc = getattr(self.config, "get_audit_attempt_magnitude_columns", None)
        _amc = _get_amc() if callable(_get_amc) else False
        self._attempt_magnitude_columns = _amc if isinstance(_amc, bool) else False
        if self._attempt_magnitude_columns and (
                self._advise_mode != "off" or self._soft_advise_mode != "off"):
            raise ValueError(
                "global_config.audit.attempt_magnitude_columns cannot be combined "
                f"with governance.advise (mode {self._advise_mode!r}) or "
                f"governance.advise_mode ({self._soft_advise_mode!r}): the "
                "advisory call is an extra attempt the column does not record. "
                "Turn one of them off."
            )
        # Retry-prompt text column (global_config.audit.retry_prompt_columns,
        # default OFF): the exact text sent on each governance retry,
        # recorded into the raw JSONL trace only (never the CSV; see the
        # getter's docstring). Flag-OFF: attempt_prompts stays None end to
        # end and no key is added anywhere. Read after the attempt-columns
        # refusal check above: this flag has no such conflict of its own, so
        # ordering it after the check that DOES apply keeps every "refuse an
        # invalid combination" raise grouped together, ahead of flags that
        # merely record something.
        _get_rpc = getattr(self.config, "get_audit_retry_prompt_columns", None)
        _rpc = _get_rpc() if callable(_get_rpc) else False
        self._retry_prompt_columns = _rpc if isinstance(_rpc, bool) else False
        # Opt-in full context snapshot in raw JSONL trace (default OFF, JSONL-only).
        _get_cs = getattr(self.config, "get_audit_context_snapshot", None)
        _cs = _get_cs() if callable(_get_cs) else False
        self._context_snapshot = _cs if isinstance(_cs, bool) else False
        # Agent-state audit columns (global_config.audit.state_columns,
        # default none): each listed state key is written as state_<key>.
        _get_scol = getattr(self.config, "get_audit_state_columns", None)
        _scol = _get_scol() if callable(_get_scol) else []
        self._audit_state_columns = (
            tuple(_scol) if isinstance(_scol, (list, tuple))
            and all(isinstance(k, str) for k in _scol) else ()
        )
        # Framework-aware labels parity. Two evaluators read
        # this flag from two places — AgentValidator from the config object it
        # was constructed with, the ThinkingValidator from whatever the
        # dispatcher resolved — and before this check they could disagree
        # silently, so one evaluator recorded a `construct_missing` WARNING for a
        # construct the other fabricated as "M" and fired on. State the resolved
        # value once per engine and say so loudly when the two do not match.
        self._framework_aware_labels = _resolve_framework_aware_labels(self.config)
        self._log_framework_aware_label_parity()
        # Opt-in corrected status/truth columns. Resolved once, coerced to
        # a real bool for the same reason as _count_llm_calls above.
        self._corrected_status_columns = _corrected_status_flag(self.config)
        # P1e: state the RESOLVED value once per engine. The flag fails closed
        # by design, so "I set it in YAML" and "it never reached the engine"
        # produce identical artifacts unless the engine says which happened.
        logger.info(
            "[Audit] corrected_status_columns=%s "
            "(ON adds execution_path, corrects fallback_activated / rules_*_hit "
            "/ mem_top_*, and writes a row for aborted steps)",
            self._corrected_status_columns,
        )
        # P2d: sentinel rows that could not be written. Surfaced in
        # run_integrity.json — a failed sentinel write is a missing row, which
        # is the same denominator hole the sentinel exists to close.
        self._audit_sentinel_write_failures = 0
        # The LLM-failure
        # abort-rate safeguard. Backoff is wired separately, into
        # ExperimentRunner.get_llm_invoke (broker/utils/llm_safeguard.py) --
        # this engine owns the per-DECISION rolling window instead, since
        # process_step is the one place that sees both failure signals for a
        # decision (the provider call's final success flag, and whether the
        # output ever parsed) for ANY llm_invoke it is given, not only the
        # framework's own get_llm_invoke path. Coerced the same defensive way
        # as every other config-resolved flag above: a MagicMock config (most
        # of this file's own tests) returns a Mock, not a dict, from a bare
        # getattr call, and must resolve to the disabled default rather than
        # raise out of __init__. A FRESH tracker per engine instance, never a
        # module-level singleton like GovernanceAuditor -- two engines in one
        # process (two tests, two arms of one script) must never share a
        # window.
        _get_safeguard = getattr(self.config, "get_llm_safeguard_config", None)
        _safeguard_raw = _get_safeguard() if callable(_get_safeguard) else None
        self._llm_safeguard = (
            LLMSafeguardConfig.from_dict(_safeguard_raw)
            if isinstance(_safeguard_raw, dict) else LLMSafeguardConfig()
        )
        self._llm_abort_tracker = LLMAbortTracker(self._llm_safeguard)
        # C1: the uncategorised-rule tally is a module global, so a second run
        # in the same interpreter (a seed sweep driven from one script) would
        # otherwise report the FIRST run's rule ids as well as its own. Cleared
        # here, next to the counter above, because engine construction is the
        # one point every run passes through exactly once.
        _reset_uncategorised_rules()
        # Same reasoning for the world-rule evaluability tally — a
        # seed sweep in one interpreter would otherwise carry the first run's
        # unevaluable-row count into the second run's run_integrity.json.
        try:
            from broker.core.run_integrity import reset_world_rule_evaluability

            reset_world_rule_evaluability()
        except Exception as exc:  # noqa: BLE001 — side-artifact tally only
            logger.debug(f"[Integrity] world-rule tally reset skipped: {exc}")
        # Same reasoning for the per-decider row census.
        try:
            from broker.core.run_integrity import (
                reset_decider_row_counts, set_declared_deciders,
            )

            reset_decider_row_counts()
            # P1-b: the census can only see an arm that produced a row.
            # Record what the CONFIG asked for, here, where the config
            # object is in hand — that is the only way run_integrity can
            # report an arm that produced NONE, which is the failure a
            # mixed-population CSV cannot show on its own. Recorded only
            # when the columns are on, so a plain all-LLM run leaves the
            # keys absent exactly as before.
            _dflag = getattr(self.config, "get_audit_decider_columns", None)
            _dnames = getattr(self.config, "declared_decider_names", None)
            if callable(_dflag) and callable(_dnames) and _dflag() is True:
                set_declared_deciders(_dnames())
        except Exception as exc:  # noqa: BLE001 — side-artifact census only
            logger.debug(f"[Integrity] decider census reset skipped: {exc}")


        self.stats = {
            "total": 0,
            "approved": 0,
            "retry_success": 0,
            "rejected": 0,
            "aborted": 0
        }
        self.auditor = GovernanceAuditor()

    def set_retry_feedback_mode(self, mode: str) -> None:
        """Set the red-team objection 3 retry-feedback arm (full | placebo |
        silent) and re-run the W2 advisory-conflict check against the NEW
        value.

        Called from __init__ with the config-resolved default, so behaviour
        is identical to before this method existed when no override is
        given. ALSO called directly by a CLI override
        (examples/single_agent/run_flood.py,
        examples/irrigation_abm/run_experiment.py's --retry-feedback-mode)
        instead of those callers poking `self._retry_feedback_mode` on the
        already-built engine -- doing that bypassed the warning below
        entirely, so an operator overriding to "silent"/"placebo" on a run
        with an advisory channel already on got no warning at all, unlike a
        run where the same combination was set in YAML from the start.

        Raises ValueError on an unrecognised mode: unlike __init__'s own
        config-getter coercion (a MagicMock config's return value silently
        degrades to "full" so unit tests with mocked configs never take an
        unintended branch), a caller of this PUBLIC method is passing a
        literal string on purpose, so an unrecognised one is refused loudly
        rather than silently reinterpreted as "full".
        """
        if mode not in ("full", "placebo", "silent"):
            raise ValueError(
                f"retry_feedback_mode={mode!r} is not 'full', 'placebo', or "
                "'silent'."
            )
        self._retry_feedback_mode = mode
        logger.info("[Governance] retry_feedback_mode=%s", self._retry_feedback_mode)
        # A placebo/silent retry arm exists to isolate
        # rule content from "another attempt", but if the ADVISE channel
        # (demoted ERROR rules, `_advise_mode`) or the SOFT-RULE channel
        # (WARNING rules under `feedback`, `_soft_advise_mode`) is also live,
        # either one can still put rule-specific content into a DIFFERENT
        # prompt within the same decision (the one-shot advisory call),
        # quietly reintroducing exactly the content this arm exists to
        # remove and making a "placebo"/"silent" corpus not actually
        # content-free. Named here so the operator sees which attribute(s)
        # are the conflict, at every point the resolved mode changes.
        if self._retry_feedback_mode in ("placebo", "silent") and (
            self._advise_mode != "off" or self._soft_advise_mode != "off"
        ):
            logger.warning(
                "[Governance] retry_feedback_mode=%s while _advise_mode=%r "
                "and/or _soft_advise_mode=%r is not 'off', the retry PROMPT is "
                "content-free, but an advisory call from either channel can "
                "still show this decision rule-specific content in a "
                "DIFFERENT prompt within the same decision. A published "
                "%r corpus meant to be content-free end-to-end should "
                "set both to 'off'.",
                self._retry_feedback_mode, self._advise_mode, self._soft_advise_mode,
                self._retry_feedback_mode,
            )

    def _log_framework_aware_label_parity(self) -> None:
        """State the resolved flag once, and name any disagreement.

        Two evaluators answer "the model did not report this construct"
        differently unless they read the same flag: ``AgentValidator`` records a
        ``construct_missing`` WARNING and does not fire; ``ThinkingValidator``
        with the flag OFF fabricates ``"M"`` and fires. Half-wiring the flag
        therefore does not produce a half-fixed run — it produces a run where
        the two disagree about the SAME rule on the SAME decision, with nothing
        in the audit trail saying so. Log-only: this must never stop an engine
        from being built, and the mismatch is a configuration problem the
        operator has to see, not an exception mid-batch.
        """
        try:
            engine_value = bool(self._framework_aware_labels)
            dispatch_value = _resolve_framework_aware_labels(None)
            seen = {"engine/AgentValidator": engine_value,
                    "dispatch/ThinkingValidator": dispatch_value}
            for v in getattr(self, "validators", None) or []:
                if hasattr(v, "framework_aware_labels"):
                    seen[f"validator:{type(v).__name__}"] = bool(
                        v.framework_aware_labels)
            if len(set(seen.values())) > 1:
                logger.warning(
                    "[Validators] validators.framework_aware_labels DISAGREES "
                    "across evaluators: %s. The two condition evaluators then "
                    "answer a missing construct differently on the same "
                    "decision — one records construct_missing and does not "
                    "fire, the other assumes 'M' and fires. Load one config, or "
                    "pass the flag explicitly to build_domain_validators().",
                    seen,
                )
            elif engine_value:
                logger.info(
                    "[Validators] framework_aware_labels=True (labels resolve "
                    "against the agent type's registered alphabet; a missing "
                    "construct records construct_missing and never assumes a "
                    "middle value)")
        except Exception as exc:  # noqa: BLE001 — a log must not break construction
            logger.debug(f"[Validators] framework-aware parity check skipped: {exc}")

    def _assert_freeze_covers_thinking_rules(self) -> None:
        """Refuse an appraisal freeze that some proposal would escape.

        Checked once, for every agent type of the active profile, at engine
        construction:

        - A thinking rule whose condition reads a reasoning field that is not
          a construct label (a numeric construct, a label named without
          ``_LABEL``) would keep reading each retry's own value, so
          relabelling could still pass it while the run reports the freeze
          as on. World-state conditions read no reasoning field and are
          skipped.
        - A multi-skill agent type (``multi_skill.enabled``) validates a
          secondary proposal outside the primary proposal's retry sequence,
          which the freeze does not define; refused rather than given a
          silent meaning. (The ExperimentRunner cognitive cache is refused
          the same way at runner construction, where it is configured.)
        - A config without a callable ``items()`` cannot be checked at all,
          so it is refused rather than passed unchecked.
        """
        from ..utils.agent_config import NON_AGENT_TOP_LEVEL_KEYS, world_condition_target

        escaping: List[str] = []
        items = getattr(self.config, "items", None)
        if not callable(items):
            raise ValueError(
                "global_config.governance.appraisal_freeze is on, but the engine "
                f"config ({type(self.config).__name__}) has no callable items(), "
                "so its thinking rules cannot be checked against the freeze; "
                "refusing to run the freeze unchecked."
            )
        get_multi_skill = getattr(self.config, "get_multi_skill_config", None)
        for agent_type, block in items():
            if agent_type in NON_AGENT_TOP_LEVEL_KEYS or not isinstance(block, dict):
                continue
            if callable(get_multi_skill) and get_multi_skill(agent_type):
                raise ValueError(
                    "global_config.governance.appraisal_freeze cannot be combined "
                    f"with multi_skill.enabled (agent type {agent_type!r}): a "
                    "secondary proposal is validated outside the primary "
                    "proposal's retry sequence, which the freeze does not "
                    "define. Turn one of them off."
                )
            for rule in self.config.get_thinking_rules(agent_type):
                names: List[str] = []
                if isinstance(rule.conditions, list):
                    for cond in rule.conditions:
                        if not isinstance(cond, dict):
                            continue
                        if world_condition_target(cond)[0]:
                            continue
                        name = cond.get("construct") or cond.get("field")
                        if name:
                            names.append(str(name))
                elif rule.construct and rule.expected_levels:
                    names.append(str(rule.construct))
                for name in names:
                    if not is_construct_label_key(name):
                        escaping.append(f"{agent_type}:{rule.id} reads {name!r}")
        if escaping:
            raise ValueError(
                "global_config.governance.appraisal_freeze is on, but these "
                "thinking rules read a reasoning field that is not a construct "
                f"label (no '_LABEL' in its name), which the freeze does not "
                f"cover: {escaping}. Name the construct with '_LABEL' or turn "
                "the freeze off."
            )

    def process_step(
        self,
        agent_id: str,
        step_id: int,
        run_id: str,
        seed: int,
        llm_invoke: Callable[[str], str],
        agent_type: str = "default",
        env_context: Dict[str, Any] = None,
        decider: Optional[str] = None,
        render_check: bool = True,
        model_name: Optional[str] = None,
    ) -> SkillBrokerResult:
        """
        Process one complete decision step through skill governance.

        Flow:
        ① Build bounded context (READ-ONLY)
        ② LLM output → ModelAdapter → SkillProposal
        ③ Skill validation (registry + validators)
        ④ ApprovedSkill creation
        ⑤ Execution (simulation engine ONLY)
        ⑥ Audit trace

        ``llm_invoke`` has never been required to be an LLM — step ② is
        "whatever this callable returns, parsed and validated" and has
        been since the first version. ``decider`` is the
        registered name of what ``llm_invoke`` actually is, recorded on
        the audit row so a rule-based agent and a model-driven one are
        distinguishable in the CSV while going through identical
        validation. ``None`` means the default, ``"llm"``.

        ``render_check`` (round 5, 2026-09): gates the options-text
        parity POST-RENDER assertion (``assert_rendered_prompt_shows_options``)
        that runs right after step ②'s prompt is built. Default ``True``
        for every live call — this is the check that catches a prompt
        template whose ``{options_text}``/name-based legend never
        actually rendered (e.g. the ``BaseAgentContextBuilder`` +
        ``{options_text}`` gap ``examples/cat_model/run_cat.py`` had).
        ``broker/experiments/replay.py`` passes ``render_check=False`` —
        LOAD-BEARING, not belt-and-braces: replay feeds a RECORDED
        prompt from a PAST run into a freshly rebuilt engine, whose
        ``dynamic_skill_map`` is reconstructed independently right now,
        and the check only accepts an exact ``options_text`` match or
        every skill id present by name (round 6 removed an earlier
        shape/arity path that used to tolerate a differently-worded
        historical menu of the same size — it was unsound, see
        ``_skill_filtering.py``). Without this opt-out a replayed prompt
        whose label wording no longer matches today's rendering would
        fail the check even though nothing is actually wrong. Correct
        here regardless: replay's entire point is re-validating an
        already-happened decision against today's governance rules, not
        re-proving that some earlier run's rendering pipeline worked.
        """
        self.stats["total"] += 1
        timestamp = datetime.now().isoformat()

        # A hybrid decider records per call which path answered.
        # Cleared here so a value left by the PREVIOUS agent on this
        # thread can never be attributed to this row.
        try:
            from broker.agents.deciders import DEFAULT_DECIDER_NAME, clear_decider_path
            clear_decider_path()
            decider = decider or DEFAULT_DECIDER_NAME
        except Exception:  # noqa: BLE001 — provenance must not break a step
            decider = decider or "llm"

        # ① Build bounded context (READ-ONLY)
        context = self.context_builder.build(agent_id, step_id=step_id, run_id=run_id, env_context=env_context)
        self._inject_filtered_skills(context, agent_type)
        context_hash = self._hash_context(context)

        # Dynamic Skill Retrieval (RAG)
        # Re-alignment: Only apply RAG for advanced engines (Hierarchical, Importance, HumanCentric)
        # to maintain parity for the baseline WindowMemoryEngine benchmarks.
        should_rag = self.skill_retriever and context.get("available_skills")
        if should_rag:
            from broker.components.memory.engine import WindowMemoryEngine
            # Safely check for WindowMemoryEngine to maintain legacy parity
            mem_engine = getattr(self.context_builder, 'memory_engine', None)
            if not mem_engine and hasattr(self.context_builder, 'hub'):
                mem_engine = getattr(self.context_builder.hub, 'memory_engine', None)
            
            if isinstance(mem_engine, WindowMemoryEngine):
                should_rag = False
        
        if should_rag:
            raw_skill_ids = context["available_skills"]
            # Convert IDs to full definitions for retriever
            eligible_skills = []
            for sid in raw_skill_ids:
                s_def = self.skill_registry.get(sid)
                if s_def:
                    eligible_skills.append(s_def)
            
            # Retrieve top relevant skills
            retrieved_skills = self.skill_retriever.retrieve(context, eligible_skills)
            logger.debug(f" [RAG] Retrieved {len(retrieved_skills)} relevant skills for {agent_id}")
            
            # Update context with retrieved skill IDs
            context["available_skills"] = [s.skill_id for s in retrieved_skills]
            # Also store full definitions for ContextBuilder to show descriptions if needed
            context["retrieved_skill_definitions"] = retrieved_skills
            self._inject_options_text(
                context, [s.skill_id for s in retrieved_skills], agent_type=agent_type,
            )

        # Robust memory extraction for audit (handles nesting and stringification)
        raw_mem = context.get("memory")
        if raw_mem is None and "personal" in context:
            raw_mem = context["personal"].get("memory")
            
        if isinstance(raw_mem, str):
            # Convert bulleted string back to list for cleaner JSON logs
            memory_pre = [m.lstrip("- ").strip() for m in raw_mem.split("\n") if m.strip()]
        else:
            memory_pre = list(raw_mem).copy() if raw_mem else []
        
        # ② LLM output → ModelAdapter → SkillProposal (with retry for empty/failed parse)
        prompt = self.context_builder.format_prompt(context)
        if self._unenforced_rule_ids is not None:
            assert_told_rules_in_prompt(self.config, agent_type, context, prompt)
        # Post-render options-text parity check: every
        # check upstream (_assert_options_text_parity et al.) verifies the
        # un-rendered TEMPLATE STRING, not what actually made it into
        # `prompt` above — a legend delivered through some OTHER filled
        # placeholder is invisible to a template-only scan. This is the
        # single point every rendered prompt in this broker passes
        # through, right before the model sees it. `render_check=False`
        # is replay.py's documented opt-out — see this
        # method's docstring for why.
        if render_check:
            _personal_for_render_check = context.get("personal", {}) if isinstance(context, dict) else {}
            assert_rendered_prompt_shows_options(
                agent_type,
                prompt,
                _personal_for_render_check.get("dynamic_skill_map"),
                _personal_for_render_check.get("options_text"),
                stable_option_ids=option_numbering_flags(self.config)[0],
            )
        else:
            # Make a skipped check countable, not just inferable
            # from the `replay_` run_id prefix convention — surfaced as
            # run_integrity.json's `render_check_skipped_rows` (absent,
            # not zero, on every non-replay run).
            try:
                from broker.core.run_integrity import note_render_check_skipped
                note_render_check_skipped()
            except Exception as exc:  # noqa: BLE001 — a side counter must not break a step
                logger.debug(f"[Integrity] render_check_skipped tally skipped: {exc}")
        skill_proposal, raw_output, format_retry_count, total_llm_stats = (
            self._invoke_llm_with_retries(prompt, llm_invoke, context, agent_id, agent_type, env_context)
        )

        if skill_proposal is None:
            self.stats["aborted"] += 1
            self.auditor.log_parse_error()
            if format_retry_count > 0:
                self.auditor.log_structural_fault_terminal(format_retry_count)
            logger.error(f" [LLM:Error] Model returned unparsable output after retries for {agent_id}.")
            # This early return skips the single _write_audit_trace call
            # site below; without a sentinel an unparsable step left NO row in either
            # the JSONL or the CSV — the arm with more parse failures silently
            # ran a smaller denominator. Under corrected_status_columns a
            # sentinel row conserves the agent x year count instead.
            #
            # A safeguard-specific
            # special case here (writing the sentinel whenever the safeguard
            # was enabled, regardless of this flag) was tried and reverted --
            # it made the audit schema depend on a runtime event (did THIS
            # run happen to hit a parse failure), which is exactly the
            # inconsistency the PI ruled against. A domain that wants the
            # abort-triggering decision's own row preserved turns
            # corrected_status_columns on itself in its own config; the
            # safeguard no longer reaches into this gate at all.
            if self.audit_writer and self._corrected_status_columns:
                self._write_aborted_sentinel_trace(
                    agent_type=agent_type, run_id=run_id, step_id=step_id,
                    timestamp=timestamp, env_context=env_context, seed=seed,
                    agent_id=agent_id, raw_output=raw_output,
                    format_retry_count=format_retry_count,
                    # P1b: the real call is still in scope here. Without these
                    # the sentinel row would report a successful zero-token
                    # call that retrieved no memories — a fabricated
                    # measurement on the one row created to make a failure
                    # visible.
                    llm_stats=total_llm_stats,
                    memory_pre=memory_pre,
                    prompt=prompt,
                    # The parser's own account of why this step
                    # never produced a decision. Empty unless
                    # parsing.strict_layers is on, in which case the sentinel
                    # is the only row that can carry it.
                    parsing_warnings=list(
                        getattr(self.model_adapter, "last_parse_warnings", None) or []
                    ),
                    # The sentinel carries the same decider columns as
                    # every other row, so a mixed-population CSV has one
                    # column set rather than two.
                    decider=decider,
                    # The state the validators would have seen: it fills the
                    # audit.state_columns of the ABORTED row (the per-attempt
                    # columns are marked unobserved there).
                    state=context.get("state") if isinstance(context, dict) else None,
                    model_name=model_name,
                )
            # This decision never produced a usable proposal --
            # an unconditional failure for the abort-rate window. After the
            # sentinel trace above, so the row this decision writes to the
            # audit trail exists before a possible raise. A no-op unless the
            # safeguard is enabled (LLMAbortTracker.record short-circuits).
            self._llm_abort_tracker.record(failed=True)
            return self._create_result(SkillOutcome.ABORTED, None, None, None, ["Parse error after retries"], format_retries=format_retry_count)

        if format_retry_count > 0:
            self.auditor.log_structural_fault_resolved(format_retry_count)
            logger.info(f" [Broker:StructuralFault] {format_retry_count} format issue(s) fixed by retry for {agent_id}")

        # ③ Skill validation
        # Standardization: Decouple domain-specific keys
        if env_context is None:
            env_context = {}

        flat_state = context.get("state", {})
        flat_env = env_context

        # Diagnostic: warn on keys the agent state and env context both carry
        # with different values (equal copies are harmless and not reported)
        if __debug__:
            collisions = _conflicting_keys(flat_state, flat_env)
            if collisions:
                logger.warning(
                    f"[Governance:Diagnostic] Key collision in validation context: "
                    f"{collisions}. env_context takes precedence. "
                    f"Consider using distinct key names."
                )

        validation_context = {
            "agent_state": context,
            "agent_type": agent_type,
            "env_state": env_context,  # The "New Standard" source of truth
            **flat_state,              # Flatten agent state for custom validators
            **flat_env,                # Flat injection for legacy validator lookups
        }
        _social_ctx = _extract_social_context(context)
        if _social_ctx:
            validation_context["social_context"] = _social_ctx

        # Inject proposed magnitude into validation context (activates magnitude_cap_check)
        if skill_proposal and skill_proposal.magnitude_pct is not None:
            validation_context["proposed_magnitude"] = skill_proposal.magnitude_pct
        # Parallel lift of the multi-field setpoint dict (activates
        # ParameterBoundsValidator). Frozen domains carry parameters=={} -> key never
        # added -> validation_context byte-identical; proposed_magnitude path unchanged.
        if skill_proposal and skill_proposal.parameters:
            validation_context["proposed_parameters"] = dict(skill_proposal.parameters)

        # Appraisal freeze (global_config.governance.appraisal_freeze, default
        # OFF): start THIS decision's frozen labels with the labels its first
        # parsed attempt states. Every later validation pass of the decision
        # (governance retries, the feasible-set probe, the advisory
        # re-validations) reaches _run_validators with this same dict, which
        # adds any label an attempt states for the first time and checks the
        # attempt against the labels as first stated. Format retries carry no
        # rule content, so the first PARSED attempt is where it starts. Flag
        # OFF: the key is never set.
        if self._appraisal_freeze:
            validation_context[FROZEN_LABELS_CONTEXT_KEY] = stated_construct_labels(skill_proposal)

        validation_results = self._run_validators(skill_proposal, validation_context)
        all_validation_history = list(validation_results)
        all_valid = all(v.valid for v in validation_results)
        
        # Track initial errors for audit summary
        initial_rule_ids = set()
        for v in validation_results:
            initial_rule_ids.update(self._summary_rule_ids(v))
        
        # Diagnostic summary for User
        if self.log_prompt:
            reasoning = skill_proposal.reasoning or {}
            label_parts = []
            
            # Dynamic Label Extraction from reasoning
            # Try to get labels (config-driven)
            if self.config:
                log_fields = self.config.get_log_fields(agent_type)
                for field_name in log_fields:
                    val = None
                    # Try various casing and suffix variants
                    for variants in [field_name, field_name.upper(), f"{field_name}_LABEL", field_name.capitalize(), field_name.lower()]:
                        if variants in reasoning:
                            val = reasoning[variants]
                            break
                    if val:
                        label_parts.append(f"{field_name}: {val}")
            
            # Legacy Fallback for Strategy/Confidence if not in log_fields
            if not any("Strategy" in p for p in label_parts) and "Strategy" in reasoning:
                label_parts.append(f"Strategy: {reasoning['Strategy']}")
            if not any("Confidence" in p for p in label_parts) and "Confidence" in reasoning:
                label_parts.append(f"Confidence: {reasoning['Confidence']}")

        # Log initial validation failure (before retry loop) for diagnostic clarity
        if not all_valid:
            initial_errors = [e for v in validation_results if v and hasattr(v, 'errors') for e in v.errors]
            choice_name = skill_proposal.skill_name if skill_proposal else "parsing_failed"
            logger.warning(f" [Governance:Initial] {agent_id} | Choice: '{choice_name}' | Validation FAILED | Errors: {initial_errors}")

        # Log WARNING-level observations (non-blocking)
        for v in validation_results:
            if v.valid and hasattr(v, 'warnings') and v.warnings:
                logger.info(f" [Governance:Warning] {agent_id} | {v.warnings[0]}")

        # P0-1a: snapshot the FIRST proposal before the retry loop reassigns
        # `skill_proposal`. Cheap and unconditional (two locals); the values are
        # only written to the trace when the initial_proposal_columns flag is ON,
        # so flag-OFF runs stay byte-identical.
        initial_skill = skill_proposal.skill_name if skill_proposal else None
        initial_labels = _extract_construct_labels(skill_proposal)
        first_unenforced_broken = self._unenforced_broken(validation_results)
        attempt_skills: List[Optional[str]] = [initial_skill]
        # One group per failed attempt, filled by the retry loop only when
        # feasible_set_feedback is on (then surfaced as an audit column).
        feasible_by_attempt: Optional[List[List[str]]] = (
            [] if self._feasible_set_feedback else None
        )
        # Per-attempt records (global_config.audit.attempt_columns, default
        # OFF), kept in step with attempt_skills: each attempt's construct
        # labels and the ids of the rules that returned an ERROR on it.
        # Seeded here with attempt 0; the governance retry loop appends one
        # entry per retry. None (flag OFF) adds no audit key.
        attempt_labels: Optional[List[Optional[Dict[str, Any]]]] = (
            [construct_label_dict(skill_proposal)] if self._attempt_columns else None
        )
        attempt_failed_rules: Optional[List[Optional[List[str]]]] = (
            [self._failed_rule_ids(validation_results)]
            if self._attempt_columns else None
        )
        # Each attempt's number (audit.attempt_magnitude_columns, default
        # OFF), in step with attempt_skills. None (flag OFF) adds no key.
        attempt_magnitudes: Optional[List[Optional[float]]] = (
            [skill_proposal.magnitude_pct if skill_proposal else None]
            if self._attempt_magnitude_columns else None
        )
        # Retry-prompt text (global_config.audit.retry_prompt_columns,
        # default OFF): one entry per RETRY attempt (attempt 0's prompt is
        # already recorded as the trace's "input"), appended in
        # _governance_retry_loop. [] for a decision that never retries.
        attempt_prompts: Optional[List[str]] = (
            [] if self._retry_prompt_columns else None
        )

        # P0-1c: the single-shot advisory pass. No-op (returns its inputs, zero LLM
        # calls) unless an arm config declares global_config.governance.advise. Runs
        # BEFORE the retry loop so the advisory prompt is built from the same
        # attempt-0 proposal and the same reports arm C's first retry uses.
        skill_proposal, raw_output, validation_results, all_valid, advise_info = (
            self._advisory_pass(
                all_valid=all_valid, skill_proposal=skill_proposal,
                validation_results=validation_results,
                all_validation_history=all_validation_history,
                validation_context=validation_context,
                prompt=prompt, llm_invoke=llm_invoke, context=context,
                agent_id=agent_id, agent_type=agent_type,
                env_context=env_context, raw_output=raw_output,
                total_llm_stats=total_llm_stats,
                attempt_skills=attempt_skills,
            )
        )

        # The SOFT-RULE channel. No-op (returns its inputs and an EMPTY info
        # dict, zero LLM calls) unless a config sets
        # global_config.governance.advise_mode. Runs after the advisory pass
        # so `record` reports the findings of whatever proposal is actually going
        # into the retry loop, and before that loop so `feedback`'s advice reaches
        # the model while the decision is still open.
        skill_proposal, raw_output, validation_results, all_valid, soft_advise_info = (
            self._soft_rule_pass(
                all_valid=all_valid, skill_proposal=skill_proposal,
                validation_results=validation_results,
                all_validation_history=all_validation_history,
                validation_context=validation_context,
                prompt=prompt, llm_invoke=llm_invoke, context=context,
                agent_id=agent_id, agent_type=agent_type,
                env_context=env_context, raw_output=raw_output,
                total_llm_stats=total_llm_stats,
                attempt_skills=attempt_skills,
            )
        )

        # Governance retry loop
        skill_proposal, raw_output, validation_results, all_validation_history, all_valid, retry_count = (
            self._governance_retry_loop(
                all_valid=all_valid, skill_proposal=skill_proposal,
                validation_results=validation_results,
                all_validation_history=all_validation_history,
                validation_context=validation_context,
                prompt=prompt, llm_invoke=llm_invoke, context=context,
                agent_id=agent_id, agent_type=agent_type,
                env_context=env_context, raw_output=raw_output,
                total_llm_stats=total_llm_stats,
                attempt_skills=attempt_skills,
                feasible_by_attempt=feasible_by_attempt,
                attempt_labels=attempt_labels,
                attempt_failed_rules=attempt_failed_rules,
                attempt_prompts=attempt_prompts,
                attempt_magnitudes=attempt_magnitudes,
            )
        )

        # ④ Create ApprovedSkill or use fallback
        approved_skill, outcome = self._build_approved_skill(
            all_valid=all_valid, skill_proposal=skill_proposal,
            agent_id=agent_id, agent_type=agent_type,
            retry_count=retry_count, validation_results=validation_results,
            initial_rule_ids=initial_rule_ids,
            all_validation_history=all_validation_history,
        )
        
        # FINAL STEP SUMMARY (Console)
        if retry_count > 0:
             pass # Already logged success above
        
        # ④b Multi-skill: validate + build secondary (if enabled)
        secondary_proposal = None
        secondary_approved = None
        secondary_execution = None
        composite_errors = []
        ms_cfg = self.config.get_multi_skill_config(agent_type) if self.config else {}
        if ms_cfg and skill_proposal and all_valid:
            sec_skill = skill_proposal.reasoning.get("_secondary_skill_name")
            sec_mag = skill_proposal.reasoning.get("_secondary_magnitude_pct")
            if sec_skill:
                secondary_proposal = SkillProposal(
                    skill_name=sec_skill,
                    agent_id=agent_id,
                    reasoning={"_source": "secondary"},
                    magnitude_pct=sec_mag,
                )
                # Composite conflict check
                comp_result = self.skill_registry.check_composite_conflicts(
                    [skill_proposal.skill_name, sec_skill]
                )
                if not comp_result.valid:
                    composite_errors.extend(comp_result.errors)
                    logger.warning(f" [Multi-Skill] {agent_id} | Composite conflict: {comp_result.errors}")
                    secondary_proposal = None  # Drop conflicting secondary
                elif sec_skill == skill_proposal.skill_name:
                    composite_errors.append(f"Primary and secondary are the same: '{sec_skill}'")
                    secondary_proposal = None
                else:
                    # Validate secondary individually against the SECONDARY's
                    # own magnitude — validation_context still holds the primary's,
                    # so magnitude caps never applied to secondaries pre-fix. Copy, don't mutate (the primary's
                    # context must stay intact for the retry loop).
                    sec_context = dict(validation_context)
                    if sec_mag is not None:
                        sec_context["proposed_magnitude"] = sec_mag
                    else:
                        sec_context.pop("proposed_magnitude", None)
                    # Secondary's own setpoint dict (not the primary's, copied above)
                    if secondary_proposal and secondary_proposal.parameters:
                        sec_context["proposed_parameters"] = dict(secondary_proposal.parameters)
                    else:
                        sec_context.pop("proposed_parameters", None)
                    sec_validation = self._run_validators(
                        secondary_proposal, sec_context
                    )
                    sec_valid = all(v.valid for v in sec_validation if v)
                    if self._summary_per_decision:
                        # The second action belongs to the same decision: count
                        # its rules, but not one already counted for the
                        # primary. The primary was approved
                        # to get here, so _build_approved_skill counted exactly
                        # these ids for it.
                        counted = set(self._decision_rule_ids(
                            all_validation_history or validation_results))
                        self.auditor.log_decision([
                            rule_id for rule_id in self._decision_rule_ids(sec_validation)
                            if rule_id not in counted
                        ])
                    if sec_valid:
                        sec_params = {}
                        if sec_mag is not None:
                            sec_params["magnitude_pct"] = sec_mag
                        secondary_approved = ApprovedSkill(
                            skill_name=sec_skill,
                            agent_id=agent_id,
                            approval_status="APPROVED",
                            validation_results=sec_validation,
                            execution_mapping=self.skill_registry.get_execution_mapping(sec_skill) or "",
                            parameters=sec_params,
                        )
                    else:
                        sec_errs = [e for v in sec_validation if v for e in v.errors]
                        composite_errors.extend(sec_errs)
                        logger.warning(f" [Multi-Skill] {agent_id} | Secondary '{sec_skill}' failed: {sec_errs}")
                        secondary_proposal = None

        # ⑤ Execution (simulation engine ONLY — skip if REJECTED)
        # Track what ACTUALLY executed, separately from the
        # approved/blocked proposal — on REJECTED the registry default skill
        # runs as fallback while final_skill records the blocked proposal.
        # Surfaced in the audit trace only when the opt-in flag is ON (see
        # AgentTypeConfig.get_audit_executed_columns; default-OFF keeps
        # frozen-baseline CSVs byte-identical).
        #
        # `execution_path` names WHICH of these branches ran, so the
        # audit row states the remap rule instead of leaving an analyst to
        # re-derive it from `status` plus the domain's `on_retry_exhausted`
        # policy (which the CSV does not carry). Computed unconditionally —
        # it is one local string — and surfaced only under the flag.
        executed_skill: Optional[str] = None
        executed_via_fallback = False
        execution_path = "not_executed"
        # Set only when the default skill was projected (the
        # coupled model declares feasibility bounds); None keeps the audit row
        # free of the key, so runs without bounds keep their exact columns.
        projection_default_breach: Optional[str] = None
        # Set with projection_default_breach; True when the
        # agent's last proposal ran in place of a default that breaches too.
        projection_kept_proposal: Optional[bool] = None
        if self.simulation_engine and outcome not in (SkillOutcome.REJECTED, SkillOutcome.UNCERTAIN):
            execution_result = self.simulation_engine.execute_skill(approved_skill)
            executed_skill = approved_skill.skill_name
            execution_path = "approved"
            # ⑤b Sequential secondary execution
            if secondary_approved and execution_result.success:
                secondary_execution = self.simulation_engine.execute_skill(secondary_approved)
        elif outcome in (SkillOutcome.REJECTED, SkillOutcome.UNCERTAIN):
            # REJECTED: execute the registry's default skill as fallback so the
            # agent's state is recalculated (instead of a full no-op that
            # freezes state).
            if self.simulation_engine and self._keeps_rejected_proposal(
                    outcome, approved_skill, validation_results):
                # Model-builder opt-in: this domain treats a persistent
                # rule-violating choice as the observable, so the agent's OWN final
                # proposal executes and nothing "fell back".
                # approved_skill already carries that proposal and its execution
                # mapping (_build_approved_skill), but its numbers were cleared
                # there as for a default; the proposal runs with its own, and
                # the result reports them. Still REJECTED. (A hard or
                # deterministic blocker, e.g. a feasibility bound, never gets
                # here: _keeps_rejected_proposal declines it.)
                approved_skill = dataclasses.replace(
                    approved_skill,
                    parameters=parameters_from_proposal(skill_proposal),
                )
                execution_result = self.simulation_engine.execute_skill(approved_skill)
                executed_skill = approved_skill.skill_name
                executed_via_fallback = False
                execution_path = "rejected_proposal"
            elif self.simulation_engine:
                # get_default_skill() raises if unconfigured, so the only
                # branch left to guard is whether the configured id is actually
                # registered.
                fallback_skill = self.skill_registry.get_default_skill()
                if self.skill_registry.exists(fallback_skill):
                    fallback = ApprovedSkill(
                        skill_name=fallback_skill,
                        agent_id=approved_skill.agent_id,
                        approval_status="REJECTED_FALLBACK",
                    )
                    projection_default_breach = self._project_default_skill(
                        fallback, validation_context, agent_id
                    )
                    compared, kept = False, None
                    if (projection_default_breach
                            and projection_default_breach != DEFAULT_NOT_CHECKED
                            and outcome is SkillOutcome.REJECTED):
                        compared, kept = self._no_worse_than_default(
                            skill_proposal, fallback, validation_results,
                            validation_context, agent_id,
                        )
                    if kept is not None:
                        # The default breaches too, and the
                        # agent's last proposal (blocked by feasibility bounds
                        # only) projects no worse, so it runs instead of the
                        # default. The row stays REJECTED and is marked.
                        projection_kept_proposal = True
                        execution_result = self.simulation_engine.execute_skill(kept)
                        executed_skill = kept.skill_name
                        executed_via_fallback = False
                        execution_path = "no_worse_than_default"
                        # The result and the trace describe what ran: `kept`
                        # is still REJECTED but keeps the proposal's numbers,
                        # which the rejected object above had cleared (the
                        # runner reads approved_skill.parameters on a row
                        # that did not fall back).
                        approved_skill = kept
                    else:
                        if compared:
                            projection_kept_proposal = False
                        execution_result = self.simulation_engine.execute_skill(fallback)
                        executed_skill = fallback_skill
                        executed_via_fallback = True
                        # UNCERTAIN = the parser never produced a usable choice
                        # (approval_status is already REJECTED_FALLBACK);
                        # REJECTED = a real proposal was blocked and the registry
                        # default took its place. Both run the default skill, but
                        # only the second is the row where `final_skill` lies.
                        execution_path = (
                            "fallback" if outcome is SkillOutcome.UNCERTAIN
                            else "rejected_default"
                        )
                else:
                    logger.warning(f"Default skill '{fallback_skill}' not in registry for {approved_skill.agent_id}")
                    execution_result = ExecutionResult(success=False, state_changes={})
            else:
                execution_result = ExecutionResult(success=False, state_changes={})
        else:
            # Standalone mode: Default to pseudo-execution.
            #
            # P2-4: this branch reports success=True and records the approved
            # skill as executed although NOTHING ran — there is no simulation
            # engine to run it. Labelling it `approved` made those rows
            # indistinguishable from a row where the engine really did execute
            # the approved skill, in a column whose whole purpose is to say
            # what happened. `approved_no_engine` keeps `executed_skill` (the
            # approved skill IS the action the run attributes to the agent, and
            # every downstream executed-only analysis depends on it) while
            # naming the fact that no engine confirmed it.
            execution_result = ExecutionResult(
                success=True,
                state_changes={}
            )
            executed_skill = approved_skill.skill_name if approved_skill else None
            execution_path = "approved_no_engine" if approved_skill else "not_executed"

        # Report the execution branch's resolved action, including keep_proposal
        # guards, without repeating the policy or registry-default lookup.
        if outcome is SkillOutcome.REJECTED:
            if execution_path == "rejected_proposal":
                action = "executing it anyway"
            elif execution_path == "no_worse_than_default":
                action = (
                    "executing it: the default breaches the feasibility bounds too, "
                    "and this proposal projects no worse"
                )
            elif executed_skill is not None:
                action = f"executing default '{executed_skill}'"
            else:
                action = "no action executed"
            logger.error(
                f" [Governance:Exhausted] {agent_id} | Retries failed. "
                f"Proposal '{approved_skill.skill_name}' stays rejected; {action} "
                f"(on_retry_exhausted={self._on_retry_exhausted})"
            )
        elif outcome is SkillOutcome.UNCERTAIN:
            action = (f"Forcing fallback: '{executed_skill}'"
                      if executed_skill is not None else "No action executed.")
            logger.error(f" [Governance:Exhausted] {agent_id} | Parsing failed. {action}")

        # Capture memory state after execution (before experiment-layer updates)
        memory_post = self._get_memory_snapshot(agent_id)

        # ⑥ Audit trace
        if self.audit_writer:
            self._write_audit_trace(
                agent_type=agent_type, context=context,
                run_id=run_id, step_id=step_id, timestamp=timestamp,
                env_context=env_context, seed=seed, agent_id=agent_id,
                all_valid=all_valid, prompt=prompt, raw_output=raw_output,
                context_hash=context_hash, memory_pre=memory_pre,
                memory_post=memory_post, skill_proposal=skill_proposal,
                approved_skill=approved_skill, execution_result=execution_result,
                outcome=outcome, retry_count=retry_count,
                format_retry_count=format_retry_count,
                total_llm_stats=total_llm_stats,
                all_validation_history=all_validation_history,
                executed_skill=executed_skill,
                executed_via_fallback=executed_via_fallback,
                execution_path=execution_path,
                initial_skill=initial_skill,
                initial_labels=initial_labels,
                attempt_skills=attempt_skills,
                advise_info=advise_info,
                soft_advise_info=soft_advise_info,
                decider=decider,
                feasible_by_attempt=feasible_by_attempt,
                attempt_labels=attempt_labels,
                attempt_failed_rules=attempt_failed_rules,
                attempt_prompts=attempt_prompts,
                attempt_magnitudes=attempt_magnitudes,
                projection_default_breach=projection_default_breach,
                projection_kept_proposal=projection_kept_proposal,
                model_name=model_name,
                rule_mode_extra=({} if self._unenforced_rule_ids is None else {
                    "unenforced_rules_broken_first": first_unenforced_broken,
                    "unenforced_rules_broken_last": self._unenforced_broken(validation_results),
                }),
            )

        # This decision's outcome for the abort-rate window --
        # failed when the LAST provider call this decision made ultimately
        # did not succeed, OR the final output never parsed. skill_proposal
        # can still be None here even after the early-return branch above:
        # RetryMixin._governance_retry_loop can exhaust its retries on an
        # unparsed final attempt too (see its own "self.auditor.log_parse_error()"
        # branch). A governance-rejected but well-formed proposal is NOT a
        # failure here: that is the existing, unrelated rule-violation path.
        # After the trace write, before the row is handed back, so a raise
        # here still leaves this decision's own row on disk. A no-op unless
        # the safeguard is enabled.
        self._llm_abort_tracker.record(
            failed=(skill_proposal is None)
            or (not bool(total_llm_stats.get("llm_success", True)))
        )

        return SkillBrokerResult(
            outcome=outcome,
            skill_proposal=skill_proposal,
            approved_skill=approved_skill,
            execution_result=execution_result,
            validation_errors=[e for v in validation_results if v and hasattr(v, 'errors') for e in v.errors],
            retry_count=retry_count,
            format_retries=format_retry_count,
            secondary_proposal=secondary_proposal,
            secondary_approved=secondary_approved,
            secondary_execution=secondary_execution,
            composite_validation_errors=composite_errors,
            executed_skill=executed_skill,
            executed_via_fallback=executed_via_fallback,
        )

    def _projection_check(self):
        """The coupling adapter's projection check, or None. The coupling module
        is looked up in ``sys.modules`` rather than imported, so a run without
        coupling never loads it."""
        import sys

        adapter_mod = sys.modules.get("broker.coupling.adapter")
        if adapter_mod is None:
            return None
        engine = self.simulation_engine
        if not isinstance(engine, adapter_mod.EnvironmentCouplingAdapter):
            return None
        return getattr(engine, "projection_check", None)

    def _no_worse_than_default(
        self, skill_proposal, fallback: ApprovedSkill, validation_results: List,
        validation_context: Dict[str, Any], agent_id: str,
    ) -> Tuple[bool, Optional[ApprovedSkill]]:
        """R5 walk finding 16: after the retries, run the agent's last proposal
        instead of the default when blocking it would gain nothing.

        Called only when the default breaches a feasibility bound too. Returns
        ``(compared, kept)``. ``compared`` is False when the comparison did not
        apply: no projection check, no registered proposal, or a blocking
        result of the last attempt that is not a feasibility bound (any other
        rule keeps the default). Otherwise the margins are compared, and
        ``kept`` is the proposal as an ``ApprovedSkill`` when, for every bound
        that judges it, its margin over the coming period
        (``ProjectionCheck.margins``) is no worse than the default's; a bound
        that judges the proposal but not the default must hold. ``kept`` is
        None when the default runs as before.

        In a shared resource each agent is projected against the others' held
        controls, so a cut can breach while still being better than holding;
        before this, every cut was blocked and the default kept the higher
        control.
        """
        check = self._projection_check()
        if check is None or skill_proposal is None:
            return False, None
        if not self.skill_registry.exists(skill_proposal.skill_name):
            return False, None
        bound_names = {b.name for b in check.contract.feasibility}
        blocking = [r for r in (validation_results or []) if r is not None and not r.valid]
        if not blocking or any(
            r.metadata.get("rule_id") not in bound_names or "projected" not in r.metadata
            for r in blocking
        ):
            return False, None
        params = parameters_from_proposal(skill_proposal)
        mine = check.margins(skill_proposal.skill_name, params, validation_context, agent_id)
        if not mine:
            return False, None
        default = check.margins(
            fallback.skill_name, dict(fallback.parameters or {}), validation_context, agent_id
        )
        for name, score in mine.items():
            if name not in default:
                if not check.bound_holds(name, score):
                    return True, None
                continue
            floor = default[name]
            if score < floor - 1e-9 * max(1.0, abs(floor)):
                return True, None
        logger.warning(
            f" [Projection] {agent_id} | '{skill_proposal.skill_name}' was blocked by "
            f"{sorted({r.metadata.get('rule_id') for r in blocking})}, but the default "
            f"'{fallback.skill_name}' breaches too and this proposal projects no worse "
            f"(margins {mine} vs default {default}); it runs in place of the default."
        )
        return True, ApprovedSkill(
            skill_name=skill_proposal.skill_name,
            agent_id=agent_id,
            approval_status="REJECTED",
            validation_results=validation_results,
            execution_mapping=self.skill_registry.get_execution_mapping(
                skill_proposal.skill_name) or "",
            parameters=params,
        )

    def _project_default_skill(
        self, fallback: ApprovedSkill, validation_context: Dict[str, Any], agent_id: str
    ) -> Optional[str]:
        """Retries ran out and the default skill is about to run: project it too.

        Returns None when the simulation engine is not a coupling adapter with a
        projection check (every run without ``contract.feasibility``), and
        ``"not_checked"`` when no bound judges the default skill (every bound
        lists ``skills`` without it). Otherwise the names of the bounds the
        default would breach, joined by ``;`` (empty string when it passes; R5
        walk finding 5 split "passed" from "not judged"). A breach is logged and
        the default still runs:
        the audit row says no action was feasible. The coupling module is looked
        up in ``sys.modules`` rather than imported, so a run without coupling
        never loads it.
        """
        check = self._projection_check()
        if check is None:
            return None
        if not any(b.applies_to(fallback.skill_name) for b in check.contract.feasibility):
            return DEFAULT_NOT_CHECKED
        breaches = check.check_skill(
            fallback.skill_name, dict(fallback.parameters or {}), validation_context,
            stop_at_first=False,
        )
        names = ";".join(b.bound for b in breaches)
        if breaches:
            logger.warning(
                f" [Projection] {agent_id} | No feasible action: the default skill "
                f"'{fallback.skill_name}' also breaches {names}; it runs anyway. "
                f"{breaches[0].text}"
            )
        return names

    def _build_approved_skill(
        self, *, all_valid: bool, skill_proposal, agent_id: str,
        agent_type: str, retry_count: int, validation_results: List,
        initial_rule_ids: set, all_validation_history: Optional[List] = None,
    ):
        """Build ApprovedSkill for both approved and rejected paths.

        Returns (approved_skill, outcome). May mutate skill_proposal on
        the rejection path (clears magnitude_pct, sets magnitude_fallback).
        """
        _params = parameters_from_proposal(skill_proposal)

        if all_valid and skill_proposal:
            approved_skill = ApprovedSkill(
                skill_name=skill_proposal.skill_name,
                agent_id=agent_id,
                approval_status="APPROVED",
                validation_results=validation_results,
                execution_mapping=self.skill_registry.get_execution_mapping(skill_proposal.skill_name) or "",
                parameters=_params,
            )
            outcome = SkillOutcome.RETRY_SUCCESS if retry_count > 0 else SkillOutcome.APPROVED
            if retry_count > 0:
                self.stats["retry_success"] += 1
                ratings = []
                for k, v in (skill_proposal.reasoning or {}).items():
                    if "_LABEL" in k:
                        ratings.append(f"{k}={v}")
                rating_str = f" | {' | '.join(ratings)}" if ratings else ""
                logger.warning(
                    f" [Governance:Success] {agent_id} | Fixed after {retry_count} retries"
                    f" | Choice: '{skill_proposal.skill_name}'{rating_str}"
                )
                if not self._summary_per_decision:
                    for rule_id in initial_rule_ids:
                        self.auditor.log_intervention(rule_id, success=True, is_final=True)
            else:
                self.stats["approved"] += 1
            if self._summary_per_decision:
                # Every approved decision, not only a retried one: the advisory
                # pass can replace a blocked first proposal before any retry
                # runs, and a rule demoted to advice never opens one.
                # No blocking history counts nothing; no retry, no retry_success.
                self.auditor.log_decision(
                    self._decision_rule_ids(all_validation_history or validation_results),
                    success=True if retry_count > 0 else None,
                )
        else:
            # RETRY EXHAUSTION: proceed with REJECTED status for audit
            is_generic_fallback = (skill_proposal is None or skill_proposal.parse_layer == "default")

            if skill_proposal and skill_proposal.magnitude_pct is not None:
                # Don't mutate the original SkillProposal — carry values via _params
                # (the proposal may be referenced by audit writer, memory, or cache)
                _params = {"magnitude_pct": None, "magnitude_fallback": True}
            else:
                # A REJECTED proposal must NOT carry live setpoints into the
                # fallback ApprovedSkill. For a pure multi-param domain (magnitude_pct
                # is None) the bridge left the setpoint dict in _params; clear it so
                # "rejection discards setpoints" is self-contained, not reliant on the
                # caller's non-REJECTED execution guard. Byte-safe: when magnitude_pct
                # is None, _params is already {} for frozen domains.
                # (Both branches here clear the numbers for a default. The two
                # paths in process_step that run the rejected proposal itself,
                # keep_proposal and no_worse_than_default, put the proposal's
                # own numbers back before it executes.)
                _params = {}

            fallout_skill = (
                skill_proposal.skill_name if not is_generic_fallback
                else self.config.get_parsing_config(agent_type).get(
                    "default_skill", self.skill_registry.get_default_skill()
                )
            )

            approved_skill = ApprovedSkill(
                skill_name=fallout_skill,
                agent_id=agent_id,
                approval_status="REJECTED" if not is_generic_fallback else "REJECTED_FALLBACK",
                validation_results=validation_results,
                execution_mapping=self.skill_registry.get_execution_mapping(fallout_skill) or "",
                parameters=_params,
            )
            outcome = SkillOutcome.REJECTED if not is_generic_fallback else SkillOutcome.UNCERTAIN

            self.stats["rejected"] += 1
            if self._summary_per_decision:
                self.auditor.log_decision(
                    self._decision_rule_ids(all_validation_history or validation_results),
                    success=False,
                )
            else:
                for v in validation_results:
                    for rule_id in self._summary_rule_ids(v):
                        self.auditor.log_intervention(rule_id, success=False, is_final=True)

        return approved_skill, outcome

    def _decision_rule_ids(self, results) -> List[str]:
        """The rule ids that blocked any attempt of one decision, each once, in
        the order they first blocked (``summary_counts_per_decision``). A
        result counts when it blocked, or when ``governance.advise`` turned its
        ERROR into advice (``disposition: ADVISE``): AgentValidator logs both
        as blocks, so the summary with the option off counts both. Ids come
        from ``_summary_rule_ids``."""
        ids: List[str] = []
        for result in results or []:
            if result is None:
                continue
            advised = (getattr(result, "metadata", None) or {}).get("disposition") == "ADVISE"
            if result.valid and not advised:
                continue
            for rule_id in self._summary_rule_ids(result):
                if rule_id not in ids:
                    ids.append(rule_id)
        return ids

    def _summary_rule_ids(self, result) -> List[str]:
        """The rule ids governance_summary.json counts for one validation result.

        ``metadata["rules_hit"]``, as shipped. With
        ``global_config.governance.summary_counts_python_checks`` on, a
        BLOCKING result (``valid=False``) that has no ``rules_hit`` falls back
        to ``[metadata["rule_id"]]`` -- the shape of a Python check's result,
        and the id the audit CSV's ``failed_rules`` already shows. Non-blocking
        results (warnings, shadow results, rule exceptions) never fall back.
        Flag off: exactly ``metadata.get("rules_hit", [])``, byte-identical.
        """
        hits = result.metadata.get("rules_hit", [])
        if hits or not self._summary_counts_python_checks or result.valid:
            return hits
        rule_id = result.metadata.get("rule_id")
        if isinstance(rule_id, str) and rule_id.strip():
            return [rule_id.strip()]
        return []

    def _keeps_rejected_proposal(self, outcome, approved_skill,
                                 validation_results=None) -> bool:
        """True iff this decision should execute the agent's own rejected proposal.

        Four conditions, all required:

        1. the domain opted in (``on_retry_exhausted: keep_proposal``);
        2. the outcome is ``REJECTED`` — a real proposal that failed validation.
           ``UNCERTAIN`` means the parser never produced a usable choice, so there is
           nothing of the agent's to preserve and the default must run;
        3. the proposal names a REGISTERED skill. Membership validation can fail and
           still leave a bogus name on the proposal, and executing an unregistered
           skill would silently do nothing useful (or, in a domain whose executor
           applies side effects before matching a branch, something arbitrary).
           Mirrors the ``exists()`` guard the default path already applies;
        4. **no HARD-constraint rule was among the blockers.** This is the safety
           condition INVARIANTS AR-1a states, enforced here in code rather than left
           as prose. ``keep_proposal`` exists to preserve *behaviourally incoherent*
           choices — violating a theory rule is possible, just irrational. It must
           never resurrect a *world-infeasible* one: re-doing an irreversible action,
           exceeding an allocation cap, or paying for something unaffordable would
           put the simulated world into a state it cannot occupy, and some domain
           executors would double-charge or double-apply rather than refuse.

        On (4), note what the marker can and cannot do. ``constraint_type``/
        ``expected_terminal`` are set per validator TIER (identity + affordability =
        hard, thinking = soft), so they are the YAML section in disguise. That makes
        them reliable for what they DO flag — an identity/affordability blocker really
        is an affordance — but they under-flag: a domain may encode a physical
        constraint as a thinking rule, and this guard will not catch it. So it is a
        floor, not a proof. Classifying each rule remains the domain owner's call.
        """
        if self._on_retry_exhausted != "keep_proposal":
            return False
        if outcome is not SkillOutcome.REJECTED:
            return False
        name = getattr(approved_skill, "skill_name", None)
        if not name or not self.skill_registry.exists(name):
            return False
        for v in (validation_results or []):
            if v is None or getattr(v, "valid", True):
                continue
            meta = getattr(v, "metadata", None) or {}
            if (meta.get("constraint_type") == "hard"
                    or meta.get("expected_terminal") is True
                    or meta.get("deterministic") is True):
                logger.info(
                    "[Governance:Exhausted] keep_proposal declined for "
                    f"{getattr(approved_skill, 'agent_id', '?')}: "
                    f"'{name}' was blocked by a hard-constraint rule "
                    f"{meta.get('rules_hit') or meta.get('rule_id')}; running the "
                    "registry default instead (INVARIANTS AR-1a)."
                )
                return False
            if set(meta.get("rules_hit") or []) & _ADVISE_DENY_IDS:
                return False
        return True

    def _unenforced_broken(self, results) -> str:
        """Rules set to ``off`` / ``told`` that one attempt broke, "|"-joined."""
        ids = [str((r.metadata or {}).get("rule_id")) for r in results or [] if r.warnings]
        return "|".join(sorted(set(ids) & (self._unenforced_rule_ids or frozenset())))

    def _run_validators(self, proposal: SkillProposal, context: Dict) -> List[ValidationResult]:
        """Run every validator on one attempt. Under
        ``summary_counts_per_decision`` the validators' own per-attempt block
        counts are switched off; the engine counts the decision at its end."""
        if not self._summary_per_decision:
            return self._run_validators_once(proposal, context)
        from ..utils.governance_auditor import GovernanceAuditor
        with GovernanceAuditor.per_decision():
            return self._run_validators_once(proposal, context)

    def _run_validators_once(self, proposal: SkillProposal, context: Dict) -> List[ValidationResult]:
        """Run all validators on the skill proposal."""
        if context is None:
            context = {}

        # Appraisal freeze (global_config.governance.appraisal_freeze): when
        # process_step put this decision's frozen labels into the context,
        # first add any label THIS attempt states for the first time (a label
        # already frozen is never replaced), then give every validator a copy
        # of the proposal carrying the labels as first stated
        # (broker/core/_appraisal_freeze.py). The skill, magnitude,
        # parameters and non-label reasoning are the attempt's own. Key
        # absent (the default): the proposal is checked exactly as given.
        if proposal is not None and isinstance(context, dict):
            _frozen_labels = context.get(FROZEN_LABELS_CONTEXT_KEY)
            if _frozen_labels is not None:
                freeze_first_stated_labels(_frozen_labels, proposal)
                proposal = frozen_label_view(proposal, _frozen_labels)

        proposal_agent_type = getattr(proposal, "agent_type", None)
        agent_type = context.get("agent_type")
        if not agent_type and proposal_agent_type and proposal_agent_type != "default":
            agent_type = proposal_agent_type

        if agent_type:
            scoped_context = dict(context)
            scoped_context.setdefault("agent_type", agent_type)
            if "base_type" not in scoped_context:
                get_base_type = getattr(self.config, "get_base_type", None)
                if callable(get_base_type):
                    try:
                        base_type = get_base_type(agent_type)
                    except Exception:
                        base_type = None
                    if isinstance(base_type, str) and base_type:
                        scoped_context["base_type"] = base_type
            context = scoped_context

        results = []
        for validator in self.validators:
            result = validator.validate(proposal, context, self.skill_registry)
            if isinstance(result, list):
                results.extend(result)
            else:
                results.append(result)

        # Run custom validators
        for custom_validator_func in self.custom_validators:
            custom_results = custom_validator_func(proposal, context, self.skill_registry)
            if isinstance(custom_results, list):
                results.extend(custom_results)
            else:
                results.append(custom_results)

        # Registry-driven domain PHYSICAL dispatch (OPT-IN, default OFF). When a run
        # declares global_config.governance.dispatch_domain_physical, the engine runs
        # that domain's registered PHYSICAL-slot checks here — the production-faithful
        # alternative to a per-domain custom_validators bridge. PHYSICAL slot ONLY (not
        # the full build_domain_validators 5-tuple), so a domain that also registered
        # personal/social checks does not get them silently activated. When None
        # (every frozen domain), this is a strict no-op -> byte-identical.
        # Wave 3 (review P1-2): also accepts a {agent_type: domain} mapping for
        # mixed-domain experiments — each proposal routes to ITS agent type's
        # domain; agent types absent from the mapping get no registry dispatch.
        if self.domain_physical_dispatch:
            dispatch_domain = self.domain_physical_dispatch
            if isinstance(dispatch_domain, dict):
                dispatch_domain = dispatch_domain.get(
                    getattr(proposal, "agent_type", None) if proposal else None
                )
            if dispatch_domain:
                from broker.components.governance.validator_registry import ValidatorRegistry
                from broker.validators.governance.physical_validator import PhysicalValidator
                phys_checks = ValidatorRegistry.get_checks(dispatch_domain, "physical")
                if phys_checks:
                    phys = PhysicalValidator(builtin_checks=phys_checks)
                    phys.set_mode(ValidatorRegistry.get_validator_mode(dispatch_domain, "physical"))
                    sn = getattr(proposal, "skill_name", "") if proposal else ""
                    results.extend(phys.validate(sn, [], context))

        # Registry-level: validate LLM output against skill's output_schema
        if (proposal and proposal.skill_name and self.skill_registry
                and self.skill_registry.exists(proposal.skill_name)):
            output_fields = {}
            if proposal.magnitude_pct is not None:
                output_fields["magnitude_pct"] = proposal.magnitude_pct
            # Multi-dimensional setpoints live on proposal.parameters, not as
            # first-class proposal attributes — surface them so a skill whose
            # output_schema lists each setpoint as a required field can see them.
            # Empty {} for frozen single-scalar domains -> output_fields unchanged
            # -> byte-identical (magnitude_pct path untouched). Reserved scalar keys
            # are excluded so a setpoint named magnitude_pct/magnitude_fallback can
            # never clobber the first-class value (mirrors the _audit_helpers
            # proposed_param_* exclusion).
            for _pk, _pv in (proposal.parameters or {}).items():
                if _pk not in ("magnitude_pct", "magnitude_fallback"):
                    output_fields[_pk] = _pv
            # Reverse-lookup: find which numbered option maps to this skill_name
            # so the 'decision' field expected by output_schema is populated.
            agent_ctx = context.get("agent_state", {})
            personal = agent_ctx.get("personal", {}) if isinstance(agent_ctx, dict) else {}
            skill_map = personal.get("dynamic_skill_map", {})
            for num_str, sid in skill_map.items():
                if sid == proposal.skill_name:
                    try:
                        output_fields["decision"] = int(num_str)
                    except (ValueError, TypeError):
                        output_fields["decision"] = num_str
                    break
            schema_result = self.skill_registry.validate_output_schema(
                proposal.skill_name, output_fields
            )
            if schema_result:
                if not schema_result.valid:
                    schema_result.metadata["rules_hit"] = ["output_schema_violation"]
                    # rule_id so the audit CSV's failed_rules column names this
                    # producer instead of "Unknown".
                    # Byte-safe: zero output_schema violations exist in the
                    # frozen mock baselines (verified before adding).
                    schema_result.metadata.setdefault("rule_id", "output_schema_violation")
                    logger.debug(f"[OutputSchema] {proposal.skill_name}: {schema_result.errors}")
                results.append(schema_result)

        # Registry-level: check YAML preconditions against agent state
        if (proposal and proposal.skill_name and self.skill_registry
                and self.skill_registry.exists(proposal.skill_name)):
            agent_ctx = context.get("agent_state", {})
            state = agent_ctx.get("state", {}) if isinstance(agent_ctx, dict) else {}
            precond_result = self.skill_registry.check_preconditions(
                proposal.skill_name, state
            )
            if precond_result:
                if not precond_result.valid:
                    precond_result.metadata["rules_hit"] = ["precondition_violation"]
                    # Named for failed_rules attribution (review W1, same
                    # byte-safety basis as output_schema_violation: zero
                    # precondition violations in the frozen mock baselines —
                    # every frozen failed_rules cell is the single "Unknown"
                    # from the format check).
                    precond_result.metadata.setdefault("rule_id", "precondition_violation")
                    logger.debug(f"[Precondition] {proposal.skill_name}: {precond_result.errors}")
                results.append(precond_result)

        # P0-1c: the ADVISE disposition rewrite, applied at this single return so
        # EVERY validation pass in a decision agrees — the first pass, the retry
        # loop's re-validation (_retry_loop.py), the multi-skill secondary path, and
        # the advisory pass's own re-validation. Applying it anywhere earlier would
        # let the retry loop re-derive the rule UN-demoted and block on it, and would
        # permanently desync EarlyExit's prev/current blocking-rule comparison.
        # Flag OFF => empty allowlist => demote() returns this same list object.
        return demote(results, self._advise_rule_ids)

    def _create_result(self, outcome, proposal, approved, execution, errors, format_retries: int = 0) -> SkillBrokerResult:
        return SkillBrokerResult(
            outcome=outcome,
            skill_proposal=proposal,
            approved_skill=approved,
            execution_result=execution,
            validation_errors=errors,
            retry_count=0,
            format_retries=format_retries
        )
    
    def get_stats(self) -> Dict[str, Any]:
        """Get broker statistics."""
        total = self.stats["total"]
        if total == 0:
            return {**self.stats, "approval_rate": "N/A"}
        
        approved = self.stats["approved"] + self.stats["retry_success"]
        return {
            **self.stats,
            "approval_rate": f"{approved/total*100:.1f}%",
            "first_pass_rate": f"{self.stats['approved']/total*100:.1f}%"
        }
