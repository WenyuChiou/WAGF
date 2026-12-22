"""Generate a minimal working WAGF domain skeleton.

Usage::

    python -m broker.tools.scaffold_domain energy_consumer \\
        --output examples/energy_demo \\
        --skills "increase_use,maintain_use,decrease_use"

The default framework is PMT. Use ``--framework custom`` to scaffold a
cognition package, or ``--physical-only`` for decisions without appraisal.

Edit the generated configuration, prompt, and world to match your domain,
then validate and run the case::

    python -m broker.tools.validate_prompt examples/energy_demo/config/agent_types.yaml
    python -m broker.run examples/energy_demo/config/agent_types.yaml --model mock --years 2 --agents 3

Case-local factory imports are handled by ``broker/run/_imports.py``.
See ``docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md`` for the full walkthrough.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from textwrap import dedent, indent
from typing import List


# ---------------------------------------------------------------------------
# Template generators
# ---------------------------------------------------------------------------

def gen_package_init(domain: str, framework: str) -> str:
    """Top-level ``__init__.py`` — registers DomainPack + validators."""
    # NOTE: the continuation line carries the same 8-space indent as the
    # dedent() template body below, so dedent strips it uniformly. A bare
    # column-0 continuation here would zero-out dedent's common prefix and
    # emit an __init__.py with IndentationError (caught on the
    # custom-framework path).
    cognition_import = (
        f"from .cognition import register_{domain}_framework\n"
        f"        register_{domain}_framework()"
    ) if framework == "custom" else "# Using pre-registered framework — no cognition module needed."

    return dedent(f"""
        \"\"\"WAGF domain package: {domain}.

        Scaffolded by ``broker.tools.scaffold_domain``. Edit each module to
        describe your domain. After edits, run::

            python -m broker.tools.validate_prompt config/agent_types.yaml

        before invoking any experiment.
        \"\"\"
        # Step 1 (custom framework only): register cognitive framework metadata
        # so ThinkingValidator can resolve it from YAML.
        {cognition_import}
        # Step 2: register validators with the broker's ValidatorRegistry.
        from . import validators  # noqa: F401  (side-effect import)

        # Step 3: register the DomainPack so broker pipeline uses our overrides.
        from broker.domains.registry import DomainPackRegistry
        from .adapters.{domain}_pack import {domain.title().replace("_", "")}DomainPack

        DomainPackRegistry.register("{domain}", {domain.title().replace("_", "")}DomainPack())
        """).lstrip()


def gen_readme(
    domain: str, skills: List[str], *, output_dir: Path | None = None, magnitude: bool = False,
    physical_only: bool = False,
) -> str:
    config_path = ((output_dir or Path(domain)) / "config" / "agent_types.yaml").as_posix()
    if any(char.isspace() for char in config_path):
        config_path = f'"{config_path}"'
    results_path = ((output_dir or Path(domain)) / "results" / "smoke").as_posix()
    if any(char.isspace() for char in results_path):
        results_path = f'"{results_path}"'
    mock_answer = (
        "`--model mock` answers through `mock_llm.py` (the `mock` slot under\n"
        "        `global_config.run`): a scripted answer that fills every required field of\n"
        "        the response format, so the smoke run's decisions are not REJECTED. When\n"
        "        you add a required field to the response format, add it to that answer too."
    )
    # A physical-only case has no constructs (so no
    # construct retry warnings) and no appraisal for the pack's hooks to read.
    if physical_only:
        mock_note = (
            "This case is physical-only (`psychological_framework: none`): the agent\n"
            "        names an action and no appraisal.\n"
            "        " + mock_answer + "\n"
            "        Check for audit output under `results/smoke` after the run."
        )
        pack_step = (
            "Edit `adapters/{domain}_pack.py` only if you need it: fill in\n"
            "           `reflection_status_text` if you turn on `global_config.reflection`\n"
            "           (it gives the reflection prompt its domain text); a physical-only\n"
            "           case can leave the other optional hooks as they are."
        ).format(domain=domain)
    else:
        mock_note = (
            mock_answer + "\n"
            "        Check for audit output under `results/smoke` after the run."
        )
        pack_step = (
            "Edit `adapters/{domain}_pack.py` — fill in `importance_profiles`,\n"
            "           `event_handlers`, and any domain-specific hooks."
        ).format(domain=domain)
    skill_list = "\n        ".join(f"- `{skill}`" for skill in skills)
    magnitude_step = (
        "\n"
        "        6. The action number: this skeleton was scaffolded with `--magnitude`. The\n"
        "           response field `magnitude` (`min: 0`, `max: 1`) is the fraction the agent\n"
        '           names, and `world.py` reads it as `parameters["magnitude_pct"]`.\n'
        "           `mock_llm.py` supplies a fixed fraction under `--model mock`. Keep the\n"
        "           prompt asking for a fraction, and do not turn on `multi_skill` with it.\n"
        "           If some actions do not take the number (a `maintain_*` hold), list the\n"
        "           ones that do under the field's `skills:`, for example\n"
        '           `skills: ["set_use"]`; the parser then drops a number given with any\n'
        "           other action, so a hold keeps the last value."
    ) if magnitude else ""
    return dedent(f"""
        # {domain} — WAGF domain skeleton

        Scaffolded by ``broker.tools.scaffold_domain``.

        ## Quick start

        ```bash
        # 1. Validate the scaffolded config
        python -m broker.tools.validate_prompt {config_path}

        # 2. Run a smoke experiment
        python -m broker.run {config_path} --model mock --years 2 --agents 2

        # 3. Check that what ran matches the config (exit 1 when it does not)
        python -m broker.tools.check_run_integrity {results_path}
        ```

        {mock_note}

        ## Resuming a crashed run

        `llm_journal: true` under `global_config.run` makes every run record each
        model answer to `llm_journal.jsonl` in its output folder. If a run stops
        partway (a closed window, a reboot), run the same command again with a new
        `--output` folder and `--resume-from` the crashed one:

        ```bash
        python -m broker.run {config_path} --model <model> --years <N> --output <new folder> --resume-from <crashed output folder>
        ```

        The finished years are answered from the journal and the run goes live at
        the first unfinished year. A changed setting, file or git state is refused
        before the run starts. See `docs/guides/resuming_a_run.md`.

        ## Skills declared
        {skill_list}

        ## Next steps

        1. Edit `config/prompts/agent.txt` — describe the decision the LLM is
           making and the world state. Keep the `{{response_format}}`
           placeholder; it auto-renders the JSON shape from the YAML schema.
        2. Edit `config/skill_registry.yaml` if you need to add / rename skills.
        3. Edit `validators/{domain}_validators.py` — replace the placeholder
           check with real domain rules.
        4. {pack_step}
        5. Edit `world.py` to plug in your case's world model. Add `agents`,
           `hooks` or `validators` slots under `global_config.run` when the case
           needs them (see `docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md`); the `mock`
           slot already names `mock_llm.py`.{magnitude_step}

        ## Reference
        - `examples/irrigation_abm/` — water demand reference
        - `docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md` — complete walkthrough
        """).lstrip()


def gen_skill_registry(domain: str, skills: List[str], default_skill: str | None = None) -> str:
    # `skill_registry.yaml` uses `skill_id:` (different from `agent_types.yaml`
    # actions which use `id:`). Finding #2: an earlier version of
    # this scaffold emitted `id:` and the broker's
    # GovernanceRegistry.register_from_yaml raised KeyError('skill_id') at
    # build time. Keep this aligned with the parser at
    # broker/components/governance/registry.py:70.
    skill_yaml = "\n".join(
        (f"  - skill_id: {s}\n"
         f"    domain: {domain}\n"
         f"    description: TODO — describe what skill '{s}' does.\n"
         f'    eligible_agent_types: ["agent"]')
        for s in skills
    )
    # Generic placeholder, was previously
    # ``"do_nothing"`` which is a flood-domain-specific skill name
    # registered in ``examples/governed_flood/config/skill_registry.yaml``
    # — a new-domain scaffold inherited flood-skill vocabulary in its
    # generated YAML. The placeholder only fires when ``--skills`` is
    # empty; in that case the value points to a non-existent skill
    # and experiment_builder catches it. Renaming to a TODO-marker
    # makes the intent visible.
    default = default_skill or (skills[0] if skills else "TODO_default_skill")
    # --default-skill picks it; otherwise the first skill.
    chosen = (
        "It is set by --default-skill" if default_skill
        else "It is set to the first skill (choose another with --default-skill)"
    )
    return (
        f"# Skill registry for the {domain} domain.\n"
        f"# Scaffolded by broker.tools.scaffold_domain. Edit descriptions to\n"
        f"# match your decision semantics.\n"
        f"# Variable & unit checklist: document each state/action field's unit,\n"
        f"# range, and meaning above skills (e.g. storage [maf], magnitude [0..1]).\n"
        f"domain: {domain}\n"
        f"# default_skill runs when the retries run out or the reply cannot be\n"
        f"# parsed. {chosen}; point it at the action that keeps\n"
        f"# things as they are (a maintain_* or hold action), not a guarded one.\n"
        f"default_skill: {default}\n"
        f"skills:\n"
        f"{skill_yaml}\n"
    )


def gen_agent_types_yaml(
    domain: str, skills: List[str], framework: str, *, physical_only: bool = False,
    magnitude: bool = False, default_skill: str | None = None,
) -> str:
    if physical_only:
        framework = "none"
    framework_value = f"{domain}_framework" if framework == "custom" else framework
    # Options-text parity fix: the decision field used to
    # hand-roll a hardcoded digit legend here
    # ("Numeric ID, choose ONE from: 1, 2, 3 (1=skill_a, 2=skill_b, ...)")
    # via `description:` — exactly the custom domain bug (a legend
    # that goes stale the moment RAG re-ranks the menu). No `description:`
    # is emitted for the decision field below; ResponseFormatBuilder falls
    # back to its own dynamic "Numeric ID, choose ONE from:
    # {valid_choices_text}" text (broker/components/response_format.py),
    # matching examples/irrigation_abm's pattern.

    skill_actions = "\n".join(
        (f"    - id: {s}\n"
         f'      aliases: ["{i + 1}", "{s}", "[{s}]"]\n'
         f"      description: >\n"
         f"        TODO — describe action '{s}'.")
        for i, s in enumerate(skills)
    )

    def behavioral_section(text: str, spaces: int) -> str:
        return "" if physical_only else indent(dedent(text), " " * spaces)

    rating_scale = behavioral_section("""\
        rating_scale: |
          ### RATING SCALE (You MUST use EXACTLY one of these codes):
          VL = Very Low | L = Low | M = Medium | H = High | VH = Very High

        """, 2)
    appraisal_field = behavioral_section("""\
        - {
            key: "primary_assessment",
            type: "appraisal",
            required: true,
            construct: "PRIMARY_LABEL",
            reason_hint: "One sentence on your primary appraisal of the situation.",
          }
        """, 6)
    # R3: the agent's action number, on [0, 1]. The parser reads the first
    # numeric field (magnitude_pct, then magnitude) and clamps it to min/max.
    magnitude_field = indent(dedent("""\
        - {
            key: "magnitude",
            type: "numeric",
            min: 0,
            max: 1,
            unit: "fraction",
            required: true,
            description: "Fraction from 0 to 1 (0.5 means half), for example 0.5",
          }
        """), " " * 6) if magnitude else ""
    # Every scaffold answers `--model mock` with its own mock_llm.py: the
    # built-in mock gives only the decision, and this format requires more.
    mock_slot = "\n    mock: mock_llm:build_mock"
    constructs = behavioral_section("""\
        constructs:
          primary: ["PRIMARY_LABEL"]
          secondary: []
          all: ["PRIMARY_LABEL"]

        """, 2)
    construct_parsing = behavioral_section(r"""
        preprocessor:
          { type: "smart_repair", quote_values: ["VL", "L", "M", "H", "VH"] }
        proximity_window: 35
        constructs:
          PRIMARY_LABEL:
            keywords: ["primary_assessment", "primary"]
            regex: "(?i)\\b(VL|L|M|H|VH)\\b"
          PRIMARY_REASON:
            keywords: ["primary_assessment", "primary"]
            regex: ".*"
        """.lstrip("\n"), 4)

    template = dedent("""
        # {domain} agent types config.
        # Scaffolded by broker.tools.scaffold_domain. EVERY block below is
        # required for the parser/validator pipeline to work — do NOT delete
        # one without consulting docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md.
        # Variable & unit checklist: document prompt variables, state bounds/units,
        # and appraisal label meanings here before adding rules or custom validators.

        global_config:
          run:
            # python -m broker.run config/agent_types.yaml reads these defaults;
            # command-line flags override them. Slots name module:function in this folder.
            world: world:build_world
            governance: default
            years: 3
            agent_count: 5
            # Record every model answer to llm_journal.jsonl in the output folder, so
            # a crashed run can be resumed: rerun the same command with
            # --resume-from <crashed output folder> --output <new folder>
            # (docs/guides/resuming_a_run.md). --no-llm-journal turns it off.
            llm_journal: true
            output: results/smoke{mock_slot}

          audit:
            initial_proposal_columns: {audit_appraisals}
            attempt_columns: {audit_appraisals}
            corrected_status_columns: true{magnitude_audit}

          memory:
            # python -m broker.run builds this engine: window (keeps the last
            # window_size memories) or humancentric (recent memories plus the
            # important ones it keeps in long-term memory). The last three keys
            # are read only by humancentric.
            engine_type: window
            window_size: 5
            consolidation_threshold: 0.6
            top_k_significant: 2
            decay_rate: 0.1

          reflection:
            # Off until enabled is true. When on, each agent writes a short
            # answer every interval years; it is stored as a memory with
            # importance importance_boost.
            enabled: false
            # Replace with what your agents face and what they decide about, as
            # two nouns with no action verb or direction (e.g. "floods and your
            # home", "your water supply and your choices"). The framework asks
            # "What do your recent years tell you about <topic>?".
            topic: "your situation and your decisions"
            interval: 1
            importance_boost: 0.9

          llm:
            model: "command-line-override"
            num_ctx: 4096
            num_predict: 1024
        {llm_retries}
          governance:
            max_retries: 3
        {reports_per_retry}    domain: {domain}
            # Opt-in: dispatch this domain's registered PHYSICAL checks directly.
            # Default-OFF elsewhere so frozen paper runs stay byte-identical.
            dispatch_domain_physical: true
            # Count blocks by Python checks (which name their rule by rule_id)
            # in governance_summary.json, as the audit CSV's failed_rules does.
            summary_counts_python_checks: true
            # Count each rule once per decision, and each blocked decision once
            # as retry_success or retry_exhausted (otherwise a YAML rule counts
            # once per blocked attempt plus once more at the end).
            summary_counts_per_decision: true

        shared:
        {rating_scale}  response_format:
            delimiter_start: "<<<DECISION_START>>>"
            delimiter_end: "<<<DECISION_END>>>"
            fields:
              - {{ key: "reasoning", type: "text", required: true,
                  description: "Explain your thought process in 2-3 sentences BEFORE choosing." }}
        {appraisal_field}{magnitude_field}      - {{
                  key: "decision",
                  type: "choice",
                  required: true,
                }}

        agent:
          agent_type: agent
          psychological_framework: {framework_value}
          prompt_template_file: prompts/agent.txt
          inherit_shared: true

          memory:
            # Rules correct only the current decision (Invariant 7): every
            # year's memory line reads "Year N: Action carried out: X.", the
            # same whether the agent's answer ran or a default replaced it.
            rejection_line_style: executed

          actions:
        {skill_actions}

        {constructs}  parsing:
            decision_keywords: ["decision", "choice", "action"]
            # Runs when the retries run out or the reply cannot be parsed; keep it
            # the same as default_skill in skill_registry.yaml (the hold action).
            default_skill: "{default_skill}"
            strict_mode: true
        {construct_parsing}
          log_fields: {log_fields}

          rules: []
        """).lstrip()
    return template.format(
        domain=domain,
        mock_slot=mock_slot,
        magnitude_field=magnitude_field,
        # The first-proposed and each attempt's number.
        magnitude_audit="\n    attempt_magnitude_columns: true" if magnitude else "",
        framework_value=framework_value,
        # Both opt-ins emit appraisal columns even when there are no labels.
        audit_appraisals="false" if physical_only else "true",
        skill_actions=skill_actions,
        default_skill=default_skill or (skills[0] if skills else "TODO_default_skill"),
        llm_retries="" if physical_only else "    max_retries: 2\n",
        reports_per_retry="" if physical_only else "    max_reports_per_retry: 3\n",
        rating_scale=rating_scale,
        appraisal_field=appraisal_field,
        constructs=constructs,
        construct_parsing=construct_parsing,
        log_fields="[]" if physical_only else '["primary_assessment"]',
    )


def gen_prompt(
    domain: str, skills: List[str], *, physical_only: bool = False, magnitude: bool = False,
) -> str:
    # Options-text parity fix: the scaffolder used to render
    # ``Available actions: {skills}`` plus a hand-written, hardcoded
    # "1 = skill_a / 2 = skill_b" digit legend — exactly the
    # custom domain bug shape ({skills} is never filled by
    # TieredContextBuilder, and a hardcoded legend goes stale the moment
    # RAG skill retrieval re-ranks the menu). Every scaffolded domain now
    # renders the live, broker-filled {options_text} list instead, which
    # is built from (and always matches) the SAME order
    # dynamic_skill_map decodes against, and picks up each skill's
    # description from skill_registry.yaml (including the "TODO —
    # describe..." placeholder gen_skill_registry() emits there, until
    # the domain author fills it in — no duplicate TODO list needed here).
    if physical_only:
        decision_instruction = (
            "Consider your situation and the rules you operate under, then choose ONE action below."
        )
        rating_scale = ""
        appraisal_instruction = ""
    else:
        decision_instruction = (
            "Consider your situation, then assess your primary appraisal and choose\n"
            "ONE action below."
        )
        rating_scale = "{rating_scale}\n\n"
        appraisal_instruction = "- Use EXACTLY one of: VL, L, M, H, VH for the appraisal label.\n"
    if magnitude:
        # The action number is a fraction: the parser clamps anything above 1.
        appraisal_instruction += (
            '- "magnitude" MUST be a fraction from 0 to 1: 0.5 means half, 1 means all of it.\n'
        )
    return dedent("""
        {{narrative_persona}}

        It is time to make your annual {domain} decision.

        Your memory of recent events:
        {{memory}}

        {decision_instruction}

        Available actions:
        {{options_text}}

        {rating_scale}Please respond using the EXACT JSON format below.
        {appraisal_instruction}- "decision" MUST be the NUMERIC ID.

        {{response_format}}
        """).lstrip().format(
            domain=domain,
            decision_instruction=decision_instruction,
            rating_scale=rating_scale,
            appraisal_instruction=appraisal_instruction,
        )


def gen_validators_init(domain: str) -> str:
    checks_const = f"{domain.upper()}_PHYSICAL_CHECKS"
    return dedent(f"""
        \"\"\"{domain} validator registrations.

        Phase 6C-v4 reminder: only ('physical', 'personal', 'social',
        'semantic') slots accept Python checks. Thinking-level
        rules must go via the YAML ``thinking_rules:`` block in
        ``config/agent_types.yaml`` (consumed by ThinkingValidator), not here.

        Registration mirrors examples/irrigation_abm/validators/__init__.py:
        ``ValidatorRegistry.register(domain, slot, checks_list)`` at import time.
        \"\"\"
        from .{domain}_validators import {checks_const}

        try:
            from broker.components.governance.validator_registry import ValidatorRegistry

            ValidatorRegistry.register("{domain}", "physical", list({checks_const}))
        except ImportError:
            # broker not importable (e.g. minimal install) — skip registration.
            pass
        """).lstrip()


def gen_validators(domain: str) -> str:
    checks_const = f"{domain.upper()}_PHYSICAL_CHECKS"
    return dedent(f"""
        \"\"\"{domain} validator check functions.

        Each check has signature ``(skill_name, rules, context) -> List[ValidationResult]``.
        Return ``[]`` to PASS; return ``[ValidationResult(valid=False, ...)]`` to REJECT.
        These checks are registered with ``ValidatorRegistry`` for this domain and
        run because ``config/agent_types.yaml`` sets
        ``governance.dispatch_domain_physical: true``. A check wired instead through
        ``global_config.run.validators`` has a different signature,
        ``(proposal, context, skill_registry) -> ValidationResult``; see
        docs/guides/model_state_in_prompt_and_checks.md, section 2. Use one way per
        check, not both.
        Only the physical / personal / social / semantic
        slots accept Python checks; thinking-level coherence rules go in
        ``config/agent_types.yaml`` under the ``thinking_rules:`` key (consumed by
        ThinkingValidator), NOT here. Reference: examples/irrigation_abm/validators/.
        \"\"\"
        from __future__ import annotations

        from typing import Any, Dict, List

        from broker.governance.rule_types import GovernanceRule
        from broker.interfaces.skill_types import ValidationResult


        def placeholder_physical_check(
            skill_name: str, rules: List[GovernanceRule], context: Dict[str, Any]
        ) -> List[ValidationResult]:
            \"\"\"Always passes — replace with a real physical-feasibility rule.

            Examples of real checks (state-precondition / immutability):
              * budget check: reject if cost > agent budget
              * cooldown check: reject if action taken too recently
              * eligibility check: reject if agent state precludes action

            Reject by returning a populated list, e.g.::

                if int(context.get("budget", 0)) < cost:
                    return [ValidationResult(
                        valid=False,
                        validator_name="{domain}_budget",
                        errors=["insufficient budget for this action"],
                        # deterministic blocks let the retry loop EarlyExit
                        # instead of burning all retries. rule_id names the
                        # rule in the audit CSV (failed_rules) and in
                        # governance_summary.json.
                        metadata={{
                            "category": "physical",
                            "rule_id": "{domain}_budget",
                            "deterministic": True,
                        }},
                    )]
            \"\"\"
            return []


        {checks_const} = (
            placeholder_physical_check,
        )
        """).lstrip()


def gen_domain_pack(domain: str, framework: str = "pmt") -> str:
    class_name = domain.title().replace("_", "") + "DomainPack"
    # Match gen_agent_types_yaml's framework resolution (custom -> <domain>_framework).
    framework_value = f"{domain}_framework" if framework == "custom" else framework
    return dedent(f"""
        \"\"\"{domain} DomainPack.

        Subclass of DefaultDomainPack — only override what differs from the
        no-op defaults. Most methods can stay as the parent's default while you
        prototype.
        \"\"\"
        from typing import Any, Dict, List, Optional, Set

        from broker.domains.default import DefaultDomainPack


        class {class_name}(DefaultDomainPack):
            \"\"\"DomainPack for the {domain} domain.

            See broker/domains/protocol.py for the full method list — most
            hooks have sensible no-op defaults from DefaultDomainPack you
            can ignore at first.
            \"\"\"

            # --- Identity / labels --------------------------------------------------

            @property
            def name(self) -> str:
                return "{domain}"

            def psychological_framework(self) -> str:
                \"\"\"Framework label the ThinkingValidator resolves for this
                domain — MUST match config/agent_types.yaml's
                ``psychological_framework``. Dispatch reads THIS (the pack), not
                the YAML field, so leaving DefaultDomainPack's "" escape-hatch
                would silently ignore your YAML framework choice. For a 'custom'
                framework, register its metadata first (see cognition/).\"\"\"
                return "{framework_value}"

            def reflection_status_text(self, context: Any) -> Optional[str]:
                \"\"\"One-line agent-state summary for reflection prompts (canonical
                signature — consumers pass a reflection context, not the agent).\"\"\"
                return f"{{getattr(context, 'agent_id', 'agent')}} status: TODO — describe."

            # --- Importance scoring --------------------------------------------------

            def importance_profiles(self) -> Dict[str, float]:
                \"\"\"Event-type → base importance score (0-1). Used by the memory engine.\"\"\"
                return {{
                    "default_event": 0.5,
                }}

            def compute_importance(self, context: Any, base: float = 0.5) -> float:
                \"\"\"Per-event importance (consumers call (context, base); keep this
                signature). Customize by inspecting context; defaults to
                DefaultDomainPack behavior.\"\"\"
                return super().compute_importance(context, base)

            # --- Skill-emotion mapping (optional) -----------------------------------

            def classify_emotion(self, decision: str, context: Any) -> str:
                \"\"\"Map a decision to one emotion. Keep this consumer-call signature;
                customize by inspecting decision/context.\"\"\"
                return super().classify_emotion(decision, context)

            def skill_emotion_metadata(self, skill_name: str) -> Dict[str, Any]:
                \"\"\"Optional per-skill emotional flavor. Keep the skill_name
                parameter; experiment_runner calls this per skill.\"\"\"
                return super().skill_emotion_metadata(skill_name)

            # --- Multi-agent group barrier text (optional) --------------------------

            def mg_barrier_text(self, profile: Dict[str, Any]) -> str:
                \"\"\"Barrier text from the agent's profile dict (canonical signature).\"\"\"
                return ""

            def extreme_actions(self) -> Set[str]:
                \"\"\"Skill IDs flagged as 'extreme' for prompt warnings.\"\"\"
                return set()
        """).lstrip()


def gen_world(domain: str, *, magnitude: bool = False) -> str:
    if magnitude:
        return gen_world_magnitude(domain)
    return dedent(f"""
        \"\"\"World model for the {domain} domain.\"\"\"

        from broker.interfaces.skill_types import ExecutionResult


        class SyntheticEnvironment:
            \"\"\"Small stand-in for the domain ABM used by scaffold smoke runs.\"\"\"

            def __init__(self):
                self.current_year = 0

            def advance_step(self):
                self.current_year += 1
                return {{
                    "current_year": self.current_year,
                    # TODO: replace with a domain variable from your ABM.
                    "domain_signal": 0.5,
                }}

            def execute_skill(self, approved_skill):
                return ExecutionResult(success=True, state_changes={{}})


        def build_world(ctx):
            \"\"\"Build the case's own model here. ctx is a broker.run.RunContext.\"\"\"
            return SyntheticEnvironment()
        """).lstrip()


_WORLD_MAGNITUDE = '''\
"""World model for the __DOMAIN__ domain (scaffolded with --magnitude)."""

from broker.interfaces.skill_types import ExecutionResult


class SyntheticEnvironment:
    """Small stand-in for the domain ABM used by scaffold smoke runs."""

    def __init__(self):
        self.current_year = 0
        self.last_fraction = None

    def advance_step(self):
        self.current_year += 1
        return {
            "current_year": self.current_year,
            # TODO: replace with a domain variable from your ABM.
            "domain_signal": 0.5,
        }

    def execute_skill(self, approved_skill):
        # "magnitude_pct" is only the name of the carrier. It holds the agent's
        # action number as the response field `magnitude` declares it: a fraction
        # on [0, 1]. It is absent when the model gave none, and for an action the
        # field's `skills:` list leaves out (a hold keeps the last value).
        fraction = approved_skill.parameters.get("magnitude_pct")
        if fraction is None:
            return ExecutionResult(success=True, state_changes={})
        self.last_fraction = fraction
        # TODO: replace with the real effect of the action, scaled by `fraction`.
        return ExecutionResult(success=True, state_changes={"applied_fraction": fraction})


def build_world(ctx):
    """Build the case's own model here. ctx is a broker.run.RunContext."""
    return SyntheticEnvironment()
'''

_MOCK_LLM = '''\
"""Scripted model for `--model mock` runs of the __DOMAIN__ domain.

The built-in mock answers only the decision. This one fills every required
field of the response format in `config/agent_types.yaml`, so the decisions of
a smoke run pass the format check instead of being REJECTED.__MAGNITUDE_DOC__
broker.run loads it through the `run.mock` slot and uses it only with
`--model mock`. When you add a required field to the response format, add it
to the answer below too.
"""

import json
import re

from broker.utils.llm_utils import LLMStats
__MAGNITUDE_CONST__

def _scripted(prompt):
    options = re.findall(r"(\\d+)\\.\\s+\\w+", prompt)
    payload = {
        "reasoning": "scripted mock answer",__APPRAISAL__
        "decision": int(options[0]) if options else 1,__MAGNITUDE__
    }
    text = "<<<DECISION_START>>>\\n" + json.dumps(payload) + "\\n<<<DECISION_END>>>"
    return text, LLMStats(retries=0, success=True)


def build_mock(ctx):
    """Return one scripted responder for every agent type."""
    return _scripted
'''


def gen_world_magnitude(domain: str) -> str:
    return _WORLD_MAGNITUDE.replace("__DOMAIN__", domain)


def gen_mock_llm(domain: str, *, physical_only: bool = False, magnitude: bool = False) -> str:
    # The answer covers exactly the required fields gen_agent_types_yaml
    # writes: reasoning and decision always, the appraisal unless
    # physical_only (in the {"label", "reason"} shape the prompt asks for),
    # and the action number only with magnitude.
    appraisal = "" if physical_only else (
        '\n        "primary_assessment": {"label": "M", "reason": "scripted mock answer"},'
    )
    replacements = {
        "__DOMAIN__": domain,
        "__APPRAISAL__": appraisal,
        "__MAGNITUDE_DOC__": (
            "\nIt also gives the action number, a fixed fraction, so a smoke run shows a\n"
            "number on [0, 1] reaching `world.py`."
        ) if magnitude else "",
        "__MAGNITUDE_CONST__": "\nMOCK_FRACTION = 0.35\n" if magnitude else "",
        "__MAGNITUDE__": '\n        "magnitude": MOCK_FRACTION,' if magnitude else "",
    }
    text = _MOCK_LLM
    for marker, value in replacements.items():
        text = text.replace(marker, value)
    return text


# ---------------------------------------------------------------------------
# File-system writer
# ---------------------------------------------------------------------------

def scaffold(
    domain: str,
    output_dir: Path,
    skills: List[str],
    framework: str,
    force: bool = False,
    *,
    physical_only: bool = False,
    magnitude: bool = False,
    default_skill: str | None = None,
) -> List[Path]:
    """Write the full skeleton. Returns the list of created paths.

    Raises FileExistsError if any target file exists and ``force=False``.
    """
    if output_dir.exists() and any(output_dir.iterdir()) and not force:
        raise FileExistsError(
            f"Output dir {output_dir} is non-empty. Pass --force to overwrite."
        )

    if physical_only:
        framework = "none"

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "adapters").mkdir(exist_ok=True)
    (output_dir / "validators").mkdir(exist_ok=True)
    (output_dir / "config").mkdir(exist_ok=True)
    (output_dir / "config" / "prompts").mkdir(exist_ok=True)

    written: List[Path] = []

    def write(rel_path: str, content: str) -> None:
        full = output_dir / rel_path
        full.write_text(content, encoding="utf-8")
        written.append(full)

    write("__init__.py", gen_package_init(domain, framework))
    write("README.md", gen_readme(
        domain, skills, output_dir=output_dir, magnitude=magnitude, physical_only=physical_only,
    ))
    write("config/skill_registry.yaml", gen_skill_registry(domain, skills, default_skill))
    write(
        "config/agent_types.yaml",
        gen_agent_types_yaml(
            domain, skills, framework, physical_only=physical_only, magnitude=magnitude,
            default_skill=default_skill,
        ),
    )
    write("config/prompts/agent.txt", gen_prompt(domain, skills, physical_only=physical_only, magnitude=magnitude))
    write("validators/__init__.py", gen_validators_init(domain))
    write(f"validators/{domain}_validators.py", gen_validators(domain))
    write("adapters/__init__.py", "")
    write(f"adapters/{domain}_pack.py", gen_domain_pack(domain, framework))
    write("world.py", gen_world(domain, magnitude=magnitude))
    write("mock_llm.py", gen_mock_llm(domain, physical_only=physical_only, magnitude=magnitude))

    if framework == "custom":
        cognition_dir = output_dir / "cognition"
        cognition_dir.mkdir(exist_ok=True)
        (cognition_dir / "__init__.py").write_text(
            dedent(f"""
                from .{domain}_framework import register_{domain}_framework
                __all__ = ["register_{domain}_framework"]
                """).lstrip(),
            encoding="utf-8",
        )
        (cognition_dir / f"{domain}_framework.py").write_text(
            dedent(f"""
                \"\"\"{domain} cognitive framework registration.

                Replace the construct list with your psychological model's
                latent variables (e.g. HBM: SUSCEPTIBILITY/SEVERITY/...,
                TPB: ATTITUDE/NORMS/CONTROL, etc).
                \"\"\"
                from broker.validators.governance.frameworks import (
                    register_behavioral_framework,
                )


                def register_{domain}_framework() -> None:
                    register_behavioral_framework(
                        name="{domain}_framework",
                        # constructs: primary / secondary / all — replace the
                        # placeholder labels with your model's latent variables;
                        # they MUST match parsing.constructs in agent_types.yaml.
                        constructs={{
                            "primary": "PRIMARY_LABEL",
                            "secondary": "PRIMARY_LABEL",
                            "all": ["PRIMARY_LABEL"],
                        }},
                        # label_order: ordinal mapping (worst -> best)
                        label_order={{"VL": 0, "L": 1, "M": 2, "H": 3, "VH": 4}},
                        # label_mappings: free-text variant -> canonical (optional)
                        label_mappings={{
                            "VERY LOW": "VL", "LOW": "L", "MEDIUM": "M",
                            "HIGH": "H", "VERY HIGH": "VH",
                        }},
                    )
                """).lstrip(),
            encoding="utf-8",
        )
        written.extend([
            cognition_dir / "__init__.py",
            cognition_dir / f"{domain}_framework.py",
        ])

    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scaffold a minimal working WAGF domain skeleton.",
    )
    parser.add_argument(
        "domain",
        help="Domain name (lowercase, snake_case). e.g. 'energy_consumer'.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output directory. Default: examples/<domain>_demo/",
    )
    parser.add_argument(
        "--skills",
        default="action_a,action_b,action_c",
        help="Comma-separated skill IDs. Default: action_a,action_b,action_c",
    )
    parser.add_argument(
        "--framework",
        choices=[
            "pmt",
            "utility",
            "financial",
            "narrative_diffusion",
            "generic",
            "custom",
        ],
        default=None,
        help=(
            "Cognitive framework. default 'pmt' is retained for backward-compat; "
            "new domains are encouraged to choose 'generic' or one of the "
            "registered frameworks. 'custom' scaffolds a cognition/ package "
            "with a framework registration boilerplate."
        ),
    )
    parser.add_argument(
        "--physical-only",
        action="store_true",
        help="Scaffold decisions without cognitive appraisal (framework 'none').",
    )
    parser.add_argument(
        "--magnitude",
        action="store_true",
        help=(
            "Add a numeric 'magnitude' response field on [0, 1] (the agent's action "
            "number), a prompt line asking for a fraction, a world.py that reads it, "
            "and a mock model that answers it."
        ),
    )
    parser.add_argument(
        "--default-skill",
        default=None,
        help=(
            "The skill that runs when the retries run out or the reply cannot be "
            "parsed; one of --skills. Default: the first skill. Pick the action "
            "that keeps things as they are (a maintain_* or hold action)."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite non-empty output directory.",
    )
    args = parser.parse_args(argv)

    if args.physical_only and args.framework is not None:
        print("ERROR: --physical-only cannot be combined with --framework", file=sys.stderr)
        return 1

    if not args.domain.replace("_", "").isalnum() or not args.domain.islower():
        print(
            f"ERROR: domain name must be lowercase snake_case (got '{args.domain}')",
            file=sys.stderr,
        )
        return 1

    skills = [s.strip() for s in args.skills.split(",") if s.strip()]
    if not skills:
        print("ERROR: --skills must list at least one skill", file=sys.stderr)
        return 1
    if args.default_skill is not None and args.default_skill not in skills:
        print(
            f"ERROR: --default-skill {args.default_skill!r} is not one of --skills {skills}",
            file=sys.stderr,
        )
        return 1

    output_dir = args.output or Path("examples") / f"{args.domain}_demo"
    # broker.run imports the case folder as a Python package, so its name
    # must be one (broker/run/_imports.py, _package_prefix).
    folder_name = output_dir.resolve().name
    if not (folder_name.isascii() and folder_name.isidentifier()):
        print(
            f"ERROR: the output folder name must be a Python identifier (letters, "
            f"digits and underscores, not starting with a digit), because "
            f"python -m broker.run imports the case folder as a package "
            f"(got '{folder_name}'). Try '{re.sub(r'[^0-9A-Za-z_]', '_', folder_name)}'.",
            file=sys.stderr,
        )
        return 1

    try:
        written = scaffold(
            args.domain, output_dir, skills, args.framework or "pmt", args.force,
            physical_only=args.physical_only, magnitude=args.magnitude,
            default_skill=args.default_skill,
        )
    except FileExistsError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    print(f"Scaffolded {len(written)} files in {output_dir}/:")
    for p in written:
        print(f"  {p.relative_to(output_dir.parent) if output_dir.parent != Path('.') else p}")

    yaml_path = output_dir / "config" / "agent_types.yaml"
    print("\nNext steps:")
    print(f"  1. python -m broker.tools.validate_prompt {yaml_path}")
    print(f"  2. Edit {output_dir}/config/prompts/agent.txt to describe the domain")
    print(f"  3. Edit {output_dir}/adapters/{args.domain}_pack.py to fill in domain hooks")
    print(f"  4. python -m broker.run {yaml_path} --model mock --years 2 --agents 3")
    print("     (--model mock answers through mock_llm.py, which fills every required response field)")
    print(f"  5. python -m broker.tools.check_run_integrity {output_dir / 'results' / 'smoke'}")
    if args.magnitude:
        print('  6. world.py reads the [0, 1] action number as parameters["magnitude_pct"]; '
              "the mock_llm.py answer gives 0.35 under --model mock")
    return 0


if __name__ == "__main__":
    sys.exit(main())
