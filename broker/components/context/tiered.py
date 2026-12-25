"""Tiered and base context builders for modular LLM prompt assembly."""
from typing import Dict, List, Any, Optional, Callable

from broker.utils.logging import setup_logger
from broker.utils.agent_config import load_agent_config
from broker.governance.rule_modes import render_told_rules

from .builder import ContextBuilder, SafeFormatter
from .providers import (
    ContextProvider,
    SystemPromptProvider,
    AttributeProvider,
    PrioritySchemaProvider,
    EnvironmentProvider,
    EnvironmentObservationProvider,
    MemoryProvider,
    DISPLAY_ORDER_CHRONOLOGICAL,
    DISPLAY_ORDER_ENGINE,
    SocialProvider,
    InstitutionalProvider,
    DynamicStateProvider,
    NarrativeProvider,
)
from broker.components.memory.engine import MemoryEngine
from broker.components.memory.year_labels import relabel_years
from broker.components.analytics.interaction import InteractionHub
from .providers import get_neighbor_summary

logger = setup_logger(__name__)


class BaseAgentContextBuilder(ContextBuilder):
    """Context builder that uses a pipeline of providers for generality."""

    def __init__(
        self,
        agents: Dict[str, Any],
        environment: Dict[str, float] = None,
        prompt_templates: Dict[str, str] = None,
        memory_engine: Optional[MemoryEngine] = None,
        providers: List[ContextProvider] = None,
        extend_providers: List[ContextProvider] = None,
        semantic_thresholds: tuple = (0.3, 0.7),
        yaml_path: Optional[str] = None,
        max_prompt_tokens: int = 16384,
    ):
        self.agents = agents
        self.prompt_templates = prompt_templates or {}
        self.semantic_thresholds = semantic_thresholds
        self.yaml_path = yaml_path
        self.max_prompt_tokens = max_prompt_tokens

        if any(t < 0.0 or t > 1.0 for t in semantic_thresholds):
            logger.warning(
                f"[Universality:Warning] semantic_thresholds {semantic_thresholds} are outside 0-1 range."
            )

        if providers is not None:
            self.providers = providers
        else:
            self.providers = [
                SystemPromptProvider(),
                AttributeProvider(),
                EnvironmentProvider(environment or {}),
                MemoryProvider(memory_engine),
            ]

        if extend_providers:
            self.providers.extend(extend_providers)

    def build(self, agent_id: str, **kwargs) -> Dict[str, Any]:
        agent = self.agents.get(agent_id)
        if not agent:
            return {"agent_id": agent_id, "error": "Agent not found"}

        context = {
            "agent_id": agent_id,
            "agent_name": getattr(agent, "name", agent_id),
            "agent_type": getattr(agent, "agent_type", "default"),
            "available_skills": [],
        }

        for provider in self.providers:
            provider.provide(agent_id, self.agents, context, **kwargs)

        return context

    def _get_neighbor_summary(self, agent_id: str) -> List[Dict[str, Any]]:
        return get_neighbor_summary(self.agents, agent_id)

    @staticmethod
    def _format_memory(memory_val) -> str:
        """Format memory (list, dict with episodic/semantic/core, or scalar) into a prompt string."""
        def format_memory_item(memory_item) -> str:
            # Prompt must match V1 format (bare bullet, no salience tags).
            # Rationale: even an innocuous-looking "[ROUTINE]"
            # prefix on seed memories drove Gemma-3 4B's Y1 elevate rate
            # from 25% to 70% with identical content. The tag introduces
            # prompt-structure cues that small LLMs over-weight. Memory
            # salience remains expressed through RETRIEVAL ORDERING
            # (see sort by final_score/importance below) — critical
            # memories appear first in the bullet list, so an attentive
            # LLM can prioritise them without explicit labels leaking
            # into the text. This preserves the V1 prompt contract while
            # still benefiting from the upstream metadata-preserving
            # memory pipeline.
            if isinstance(memory_item, dict):
                content = str(memory_item.get("content", "")).strip()
                return f"- {content}" if content else "-"
            return f"- {memory_item}"

        if isinstance(memory_val, dict) and "episodic" in memory_val:
            lines = []
            core = memory_val.get("core", {})
            semantic = memory_val.get("semantic", [])
            episodic = memory_val.get("episodic", [])
            if core:
                lines.append("CORE: " + " ".join(f"{k}={v}" for k, v in core.items()))
            if semantic:
                lines.append("HISTORIC:")
                lines.extend(f"  {format_memory_item(m)}" for m in semantic)
            if episodic:
                lines.append("RECENT:")
                lines.extend(f"  {format_memory_item(m)}" for m in episodic)
            return "\n".join(lines) if lines else "No memories yet."
        elif isinstance(memory_val, list):
            if not memory_val:
                return "No memories yet."
            # Sort by salience DESC, but keep timestamp ASCENDING within
            # ties so equal-importance memories preserve chronological
            # (insertion) order — matches V1 behaviour for Y1 all-routine
            # seed memories. Using bare `reverse=True` on tuple would
            # reverse timestamp too, which scrambles load order.
            def _sort_key(item):
                if not isinstance(item, dict):
                    return (0.0, 0.0, 0)
                salience = item.get("final_score", item.get("importance", 0.0))
                importance = item.get("importance", 0.0)
                timestamp = item.get("timestamp", 0)
                # Negate salience/importance for descending; keep timestamp
                # ascending (natural order for equal salience).
                return (-salience, -importance, timestamp)

            ordered = sorted(memory_val, key=_sort_key)
            return "\n".join(format_memory_item(m) for m in ordered)
        elif memory_val:
            return str(memory_val)
        return "No memories yet."

    @staticmethod
    def _format_memory_engine_order(memory_val) -> str:
        """The memory list printed in the order the memory engine returned it.

        Same per-item format as ``_format_memory`` (stripped content after
        "- "; "-" for an empty one; "- {item}" for a non-dict), with no sort.
        Used for engine order and to render already sorted chronological lists."""
        if not memory_val:
            return "No memories yet."
        lines = []
        for item in memory_val:
            if isinstance(item, dict):
                content = str(item.get("content", "")).strip()
                lines.append(f"- {content}" if content else "-")
            else:
                lines.append(f"- {item}")
        return "\n".join(lines)

    def _format_memory_for_context(self, context: Dict[str, Any], memory_val) -> str:
        """Format memory in the configured display order.

        ``context["memory_display_order"]`` is set by ``MemoryProvider`` from
        ``memory.display_order``; absent or ``salience`` keeps the sort. When
        ``MemoryProvider`` set ``context["memory_year_labels"]`` (from
        ``memory.year_labels``), the "Year N:" labels are then shown against
        ``context["memory_current_year"]``."""
        display_order = context.get("memory_display_order")
        if memory_val and display_order == DISPLAY_ORDER_CHRONOLOGICAL:
            if not (isinstance(memory_val, list) and any(isinstance(m, dict) for m in memory_val)):
                raise ValueError(
                    "memory.display_order: chronological needs a memory engine that returns each "
                    "entry with its year, such as humancentric; this engine returned "
                    f"{type(memory_val).__name__} without them."
                )

            # A reflection's year is when it was written, not when something happened.
            events = [m for m in memory_val if isinstance(m, dict) and m.get("type") != "reflection"]
            # Years and the engine's stored order ("timestamp") are never compared.
            key = "year" if any(m.get("year") is not None for m in events) else "timestamp"
            dated = sorted((m for m in events if m.get(key) is not None), key=lambda m: m[key])
            shown = {id(m) for m in dated}
            text = self._format_memory_engine_order(
                dated + [m for m in memory_val if id(m) not in shown])
        elif isinstance(memory_val, list) and display_order == DISPLAY_ORDER_ENGINE:
            text = self._format_memory_engine_order(memory_val)
        else:
            text = self._format_memory(memory_val)
        style = context.get("memory_year_labels")
        if style:
            text = relabel_years(text, context.get("memory_current_year"), style)
        return text

    def format_prompt(self, context: Dict[str, Any]) -> str:
        agent_type = context.get("agent_type", "default")
        template = self.prompt_templates.get(agent_type, DEFAULT_PROMPT_TEMPLATE)

        state = context.get("state", {})
        state_str = self._format_state(state)
        perception_str = self._format_perception(context.get("perception", {}))
        objectives_str = self._format_objectives(context.get("objectives", {}))

        retrieved_defs = context.get("retrieved_skill_definitions")
        if retrieved_defs:
            skills_str = "\n".join([f"- {s.skill_id}: {s.description}" for s in retrieved_defs])
        else:
            skills_str = ", ".join(context.get("available_skills", []))

        memory_val = context.get("memory", [])
        memory_str = self._format_memory_for_context(context, memory_val)

        template_vars = {
            "agent_name": context.get("agent_name", "Agent"),
            "agent_type": agent_type,
            "state": state_str,
            "perception": perception_str,
            "objectives": objectives_str,
            "skills": skills_str,
            "memory": memory_str,
        }

        for k, v in state.items():
            if isinstance(v, (str, int, float, bool)):
                template_vars[k] = v

        perception = context.get("perception", {})
        for k, v in perception.items():
            if isinstance(v, (str, int, float, bool)):
                template_vars[k] = v

        template_vars.update(
            {k: v for k, v in context.items() if k not in template_vars and isinstance(v, (str, int, float, bool))}
        )

        # Flatten env_context primitives so
        # simulation-side per-year signals (e.g. outbreak_severity_label,
        # vaccine_supply_label, side_effect_signal) become template
        # placeholders the prompt can reference directly. Without this
        # pass, env_context lives only in context["environment_context"]
        # as a nested dict and is filtered out by the primitives-only
        # check above.
        env_ctx = context.get("environment_context", {})
        if isinstance(env_ctx, dict):
            template_vars.update(
                {k: v for k, v in env_ctx.items()
                 if k not in template_vars and isinstance(v, (str, int, float, bool))}
            )

        try:
            yaml_path = getattr(self, "yaml_path", None)
            agent_cfg = load_agent_config(yaml_path)
            rating_scale = agent_cfg.get_shared("rating_scale", "")
            if rating_scale:
                template_vars["rating_scale"] = rating_scale

            # Inject the YAML-defined JSON schema into ``{response_format}`` so
            # runs without an InteractionHub still include schema guidance
            # instead of falling back to SafeFormatter's ``[N/A]`` placeholder.
            agent_config = agent_cfg.get(agent_type)
            if agent_config:
                from broker.components.response_format import ResponseFormatBuilder
                shared_config = {
                    "response_format": agent_cfg.get_shared("response_format", {}),
                }
                rfb = ResponseFormatBuilder(agent_config, shared_config)
                # Build ``valid_choices_text`` from the flat skill-id list
                # rather than multi-line ``skills_str`` so fallback prompts stay clean.
                skill_ids = context.get("available_skills", []) or []
                vct = ", ".join(skill_ids) if skill_ids else "1, 2, or 3"
                response_format_block = rfb.build(valid_choices_text=vct)
                if response_format_block:
                    template_vars["response_format"] = response_format_block
        except Exception as e:
            logger.warning(
                f"[Context:Warning] BaseAgentContextBuilder failed to inject "
                f"rating_scale/response_format: {e}"
            )

        template_vars["told_rules"] = render_told_rules(
            load_agent_config(getattr(self, "yaml_path", None)), agent_type, template_vars, context)
        formatted = SafeFormatter().format(template, **template_vars)
        token_estimate = len(formatted) // 4
        if token_estimate > self.max_prompt_tokens:
            logger.warning(
                f"[Context:Warning] Prompt exceeds limit for {context.get('agent_id', 'unknown')}: "
                f"~{token_estimate} tokens (limit {self.max_prompt_tokens})"
            )
            raise RuntimeError(
                f"Prompt token estimate {token_estimate} exceeds limit {self.max_prompt_tokens}"
            )

        return formatted

    def _format_state(self, state: Dict[str, float], compact: bool = True) -> str:
        if compact:
            return " ".join(
                f"{k}={v:.2f}({self._semantic(v)})"
                for k, v in state.items()
                if isinstance(v, (int, float))
            )
        return "\n".join(f"- {k}: {v:.2f}" for k, v in state.items()) or "No state"

    def _semantic(self, v: float) -> str:
        if v < 0.2:
            return "VL"
        if v < 0.4:
            return "L"
        if v < 0.6:
            return "M"
        if v < 0.8:
            return "H"
        return "VH"

    def _format_perception(self, perception: Dict[str, float], compact: bool = True) -> str:
        if compact:
            return " ".join(
                f"{k}={v:.2f}" for k, v in perception.items() if isinstance(v, (int, float))
            ) or "-"
        return "\n".join(
            f"- {k}: {v:.2f}" for k, v in perception.items() if isinstance(v, (int, float))
        ) or "No signals"

    def _format_objectives(self, objectives: Dict[str, Dict], compact: bool = True) -> str:
        if compact:
            return " ".join(
                f"{n}={info.get('current', 0):.2f}{'IN' if info.get('in_range') else 'OUT'}"
                for n, info in objectives.items()
            ) or "-"

        lines = []
        for name, info in objectives.items():
            status = "IN" if info.get("in_range") else "OUT"
            current = info.get("current", 0)
            target = info.get("target", (0, 1))
            lines.append(f"- {name}: {current:.2f} ({target[0]:.2f}-{target[1]:.2f}) {status}")
        return "\n".join(lines) if lines else "No objectives"


class TieredContextBuilder(BaseAgentContextBuilder):
    """Modular Tiered Context Builder using the Provider pipeline.

    Supports optional ``social_observer`` and ``environment_observer`` hooks
    for domain-agnostic observation.
    """

    def __init__(
        self,
        agents: Dict[str, Any],
        hub: Optional["InteractionHub"] = None,
        skill_registry: Optional[Any] = None,
        global_news: List[str] = None,
        media_hub: Optional[Any] = None,
        prompt_templates: Dict[str, str] = None,
        memory_engine: Optional[MemoryEngine] = None,
        trust_verbalizer: Optional[Callable[[float, str], str]] = None,
        dynamic_whitelist: List[str] = None,
        yaml_path: Optional[str] = None,
        max_prompt_tokens: int = 16384,
        enable_financial_constraints: bool = False,
        social_observer: Optional[Any] = None,
        environment_observer: Optional[Any] = None,
        extend_providers: List[ContextProvider] = None,
        # Social-feeds params; default enable_social_feeds=False keeps callers
        # without social feeds byte-identical (no provider added).
        enable_social_feeds: bool = False,
        follower_network: Optional[Any] = None,
        social_feeds_environment: Optional[Any] = None,
        social_feeds_pack: Optional[Any] = None,
        social_feeds_top_k: int = 5,
        social_feeds_half_life_years: float = 2.0,
    ):
        self.social_observer = social_observer
        self.environment_observer = environment_observer

        providers = [
            DynamicStateProvider(dynamic_whitelist),
            AttributeProvider(),
            MemoryProvider(memory_engine),
            NarrativeProvider(),
        ]

        # Only add social/institutional providers when hub is available
        # (irrigation domain runs without InteractionHub)
        if hub is not None:
            # Pass SDK observer to SocialProvider if available
            providers.append(SocialProvider(hub, observer=social_observer))

            if getattr(hub, "environment", None):
                providers.append(InstitutionalProvider(hub.environment))

            # Add EnvironmentObservationProvider if SDK observer provided
            if environment_observer and getattr(hub, "environment", None):
                providers.append(
                    EnvironmentObservationProvider(environment_observer, hub.environment)
                )

        # Complete the half-landed v0.5.1 C2
        # social-feeds wiring. Commit eadde2a wired
        # run_unified_experiment.py to pass enable_social_feeds /
        # follower_network / social_feeds_* to THIS builder, but those
        # params only ever landed on the parallel/legacy context
        # builder that accepted them — TieredContextBuilder
        # never accepted them, so every run_unified_experiment.py
        # construction raised ``TypeError: unexpected keyword argument
        # 'enable_social_feeds'`` (RED-ing the MA-flood mock smoke since
        # eadde2a). Mirror that builder's gated append (that builder
        # itself was removed as unused dead code — see
        # CHANGELOG [Unreleased]). When the flag
        # is False (multi-agent flood default) nothing is added → byte-identical
        # provider chain. Inserted BEFORE extend_providers so the runner's
        # perception filter (documented LAST in extend_providers) stays last.
        if enable_social_feeds:
            missing = [
                name for name, val in (
                    ("social_feeds_environment", social_feeds_environment),
                    ("follower_network", follower_network),
                    ("social_feeds_pack", social_feeds_pack),
                )
                if val is None
            ]
            if missing:
                raise ValueError(
                    "enable_social_feeds=True requires non-None "
                    f"{missing} — pass them to TieredContextBuilder "
                    "(social_feeds_environment=, follower_network=, "
                    "social_feeds_pack=)"
                )
            from broker.components.context.providers import SocialMediaProvider
            providers.append(SocialMediaProvider(
                environment=social_feeds_environment,
                follower_network=follower_network,
                pack=social_feeds_pack,
                top_k=social_feeds_top_k,
                half_life_years=social_feeds_half_life_years,
            ))

        if extend_providers:
            providers.extend(extend_providers)

        super().__init__(
            agents=agents,
            prompt_templates=prompt_templates,
            providers=providers,
            yaml_path=yaml_path,
            max_prompt_tokens=max_prompt_tokens,
        )

        self.hub = hub
        self.skill_registry = skill_registry
        self.global_news = global_news or []
        self.media_hub = media_hub
        self.trust_verbalizer = trust_verbalizer
        self.yaml_path = yaml_path
        self.enable_financial_constraints = enable_financial_constraints

    def build(self, agent_id: str, **kwargs) -> Dict[str, Any]:
        agent = self.agents.get(agent_id)

        if self.hub is not None:
            context = self.hub.build_tiered_context(agent_id, self.agents, self.global_news)
            # Inject neighbor action summary (local observation of last-year decisions)
            context.setdefault("local", {})["neighbor_action_summary"] = \
                self.hub.get_neighbor_action_summary(agent_id, self.agents)
        else:
            # Fallback context when no InteractionHub (e.g., irrigation domain)
            # Mirror InteractionHub.build_tiered_context() attribute gathering
            personal = {"id": agent_id, "memory": []}

            if agent:
                # Base layer: custom_attributes (CSV/profile data)
                if hasattr(agent, "custom_attributes") and isinstance(agent.custom_attributes, dict):
                    personal.update(agent.custom_attributes)

                # Overlay: bare scalar attributes (runtime updates override static)
                for k, v in agent.__dict__.items():
                    if k == "agent_type":
                        continue
                    if not k.startswith("_") and isinstance(v, (str, int, float, bool)) and k not in ("memory", "id"):
                        personal[k] = v

                # Dynamic state overlay
                if hasattr(agent, "dynamic_state") and isinstance(agent.dynamic_state, dict):
                    for k, v in agent.dynamic_state.items():
                        if isinstance(v, (str, int, float, bool)):
                            personal[k] = v

                # Adaptation status
                if hasattr(agent, "get_adaptation_status"):
                    personal["status"] = agent.get_adaptation_status()

            context = {
                "personal": personal,
                "local": {"spatial": {}, "social": [], "visible_actions": []},
                "global": self.global_news or [],
                "institutional": {},
            }

        context["agent_id"] = agent_id
        context["agent_type"] = getattr(agent, "agent_type", "default") if agent else "default"

        # Populate state dict for identity rule evaluation (Pillar 1).
        # Extract boolean flags (whatever boolean state keys the domain set).
        # so that _inject_filtered_skills can enforce precondition-based blocking.
        personal = context.get("personal", {})
        context["state"] = {k: v for k, v in personal.items()
                            if isinstance(v, (bool, int, float, str)) and k != "name"}

        env_context = kwargs.get("env_context", {})
        if (not env_context) and self.hub is not None and getattr(self.hub, "environment", None):
            env_context = self.hub.environment.global_state

        env_context = env_context or kwargs.get("env_context", {})

        # Store env_context in the returned dict so CognitiveCache hash
        # captures year-to-year environment changes (domain-agnostic).
        if env_context:
            context["environment_context"] = env_context

        contextual_boosters_for_memory = {}

        if env_context.get("crisis_event") or env_context.get("crisis_boosters"):
            crisis_boosters = env_context.get("crisis_boosters", {})
            for tag, weight in crisis_boosters.items():
                contextual_boosters_for_memory[tag] = weight

        kwargs["contextual_boosters"] = contextual_boosters_for_memory

        for provider in self.providers:
            provider.provide(agent_id, self.agents, context, **kwargs)

        # MemoryProvider writes to context["memory"] (top-level).
        # Merge into context["personal"]["memory"] so format_prompt() can find it.
        if "memory" in context and context["memory"]:
            context.setdefault("personal", {})["memory"] = context["memory"]

        if self.media_hub:
            year = env_context.get("year", 1)
            media_context = self.media_hub.get_media_context(agent_id, year)
            if media_context:
                broadcast = media_context.get("broadcast", media_context.get("news", []))
                peer_messages = media_context.get("peer_messages", media_context.get("social_media", []))

                if broadcast:
                    context["global"] = broadcast
                if peer_messages:
                    local = context.get("local") or {}
                    local_social = local.get("social", [])
                    local["social"] = local_social + peer_messages
                    context["local"] = local

        return context

    def format_prompt(self, context: Dict[str, Any]) -> str:
        template_vars: Dict[str, Any] = {}
        agent_type = context.get("agent_type") or context.get("personal", {}).get("agent_type", "default")

        template_vars["system_prompt"] = context.get("system_prompt", "")

        p = context.get("personal", {})
        for k, v in p.items():
            if isinstance(v, (str, int, float, bool)):
                template_vars[k] = v
                template_vars[f"p_{k}"] = v

        # Format memory (list or dict) into template-ready string
        memory_val = p.get("memory", [])
        template_vars["memory"] = self._format_memory_for_context(context, memory_val)

        if isinstance(p.get("status"), dict):
            for k, v in p["status"].items():
                if k not in template_vars:
                    template_vars[k] = v

        l = context.get("local", {})
        spatial = l.get("spatial", {})
        for k, v in spatial.items():
            template_vars[k] = v
            template_vars[f"spatial_{k}"] = v

        social = l.get("social", [])
        template_vars["social_gossip"] = "\n".join([f"- {s}" for s in social]) if social else ""
        template_vars["neighbor_action_summary"] = l.get("neighbor_action_summary", "")

        g = context.get("global", [])
        template_vars["global_news"] = "\n".join([f"- {news}" for news in g]) if g else ""

        inst = context.get("institutional", {})
        for k, v in inst.items():
            template_vars[k] = v
            template_vars[f"inst_{k}"] = v

        template_vars.update(
            {k: v for k, v in context.items() if k not in template_vars and isinstance(v, (str, int, float, bool))}
        )

        # Mirror the Base flatten — env_context
        # primitives become template placeholders. See BaseAgentContextBuilder
        # comment above for rationale.
        env_ctx = context.get("environment_context", {})
        if isinstance(env_ctx, dict):
            template_vars.update(
                {k: v for k, v in env_ctx.items()
                 if k not in template_vars and isinstance(v, (str, int, float, bool))}
            )

        template_vars["personal_section"] = self._format_generic_section("MY STATUS & HISTORY", p)
        template_vars["local_section"] = self._format_generic_section("LOCAL NEIGHBORHOOD", l)
        template_vars["global_section"] = self._format_generic_section("WORLD EVENTS", {"news": g})
        template_vars["institutional_section"] = self._format_generic_section("INSTITUTIONAL & POLICY", inst)

        priority_items = context.get("priority_schema", [])
        if priority_items:
            priority_lines = ["### [CRITICAL FACTORS (Focus Here)]"]
            for item in priority_items:
                attr = item.get("attribute", "unknown").upper()
                val = item.get("value", "N/A")
                prio = item.get("priority", 0.0)
                priority_lines.append(f"- {attr}: {val} (Priority: {prio:.1f})")
            template_vars["priority_section"] = "\n".join(priority_lines)
        else:
            template_vars["priority_section"] = ""

        agent_id = p.get("id")
        agent = self.agents.get(agent_id)

        options_text = p.get("options_text", "")
        valid_choices_text = p.get("valid_choices_text", "")

        if not options_text and agent:
            available_skills = list(agent.get_available_skills())

            from broker.core._skill_filtering import (
                format_valid_choice_ids,
                option_ids_for_skills,
                option_numbering_flags,
            )
            numbering_config = load_agent_config(getattr(self, "yaml_path", None))
            stable_ids, _config_shuffle = option_numbering_flags(numbering_config)

            # Anti-positional-bias: shuffle skill ordering
            shuffle_enabled = context.get("_shuffle_skills", False)
            if stable_ids and shuffle_enabled:
                raise ValueError(
                    "stable_option_ids cannot be combined with TieredContextBuilder "
                    "skill shuffling"
                )
            if shuffle_enabled and available_skills:
                import random as _rng
                shuffle_seed = context.get("_shuffle_seed")
                if shuffle_seed is not None:
                    _rng.Random(shuffle_seed).shuffle(available_skills)
                else:
                    _rng.shuffle(available_skills)

            formatted_options = []
            dynamic_skill_map = {}

            skill_ids = [
                item.split(": ", 1)[0] if ": " in item else item
                for item in available_skills
            ]
            option_ids, stable_ids = option_ids_for_skills(
                numbering_config, agent_type, skill_ids,
            )

            for option_id, skill_item, skill_id in zip(option_ids, available_skills, skill_ids):
                skill_def = self.skill_registry.get(skill_id) if self.skill_registry else None
                desc = skill_def.description if skill_def else skill_item
                formatted_options.append(f"{option_id}. {desc}")
                dynamic_skill_map[option_id] = skill_id

            options_text = "\n".join(formatted_options)

            # Inject dynamic_skill_map for parser (Priority 1 in get_skill_map)
            personal = context.setdefault("personal", {})
            personal["dynamic_skill_map"] = dynamic_skill_map
            # This branch wrote dynamic_skill_map back into `personal` without writing
            # `options_text` back alongside it, even though it is the SAME
            # numbered list that gets rendered into the prompt just below
            # via template_vars["options_text"]. The options-text-parity
            # POST-RENDER check (broker/core/_skill_filtering.py) reads
            # `personal["options_text"]` for its exact, fast-path option
            # match — without this line it saw nothing here and had to
            # fall through to a slower check, and any OTHER downstream
            # consumer of `personal["options_text"]` (audit/logging) saw
            # a stale or missing value too.
            personal["options_text"] = options_text

            valid_choices_text = format_valid_choice_ids(option_ids, stable_ids)

        template_vars["options_text"] = options_text
        template_vars["valid_choices_text"] = valid_choices_text
        template_vars["skills_text"] = options_text
        # Forward insurance cost disclosure from provider
        template_vars["insurance_cost_text"] = p.get(
            "insurance_cost_text", context.get("personal", {}).get("insurance_cost_text", "")
        )
        # Hybrid prompt guidance for MG barrier and renewal fatigue
        template_vars["mg_barrier_text"] = p.get("mg_barrier_text", "")
        template_vars["renewal_fatigue_text"] = p.get("renewal_fatigue_text", "")

        try:
            from broker.components.response_format import ResponseFormatBuilder

            yaml_path = getattr(self, "yaml_path", None)
            cfg = load_agent_config(yaml_path)

            rating_scale = cfg.get_shared("rating_scale", "")
            if rating_scale:
                template_vars["rating_scale"] = rating_scale

            agent_config = cfg.get(agent_type)
            if agent_config:
                shared_config = {"response_format": cfg.get_shared("response_format", {})}
                rfb = ResponseFormatBuilder(agent_config, shared_config)
                response_format_block = rfb.build(valid_choices_text=valid_choices_text)
                if response_format_block:
                    template_vars["response_format"] = response_format_block
            else:
                logger.warning(f"[Context:Warning] No config found for agent_type '{agent_type}' in {yaml_path}")
        except Exception as e:
            logger.error(f"[Context:Error] Failed to inject response_format/rating_scale: {e}")

        # KV Cache Optimization: Static sections (System, Institutional, Global) placed first
        # to maximize prefix sharing across agents within the same simulation year.
        template = self.prompt_templates.get(agent_type, TIERED_DEFAULT_PROMPT_TEMPLATE)
        if "{system_prompt}" not in template:
            template = "{system_prompt}\n\n{priority_section}\n\n" + template

        # Options-text parity guard (added after silent-failure
        # review): this method can build its OWN dynamic_skill_map (the
        # ``if not options_text and agent:`` branch above) from a
        # DIFFERENT source (``agent.get_available_skills()``) and a
        # DIFFERENT shuffle (``context["_shuffle_skills"]``) than
        # SkillFilterMixin._inject_options_text — a second, previously
        # unchecked choke point. Re-checking here, against the FINAL
        # resolved ``template``, is deliberately idempotent with the
        # SkillBrokerEngine-side check (same inputs -> same verdict when
        # that check already ran); it is the ONLY check that runs when
        # this branch is the one that actually built the map.
        dyn_map = context.get("personal", {}).get("dynamic_skill_map")
        if dyn_map:
            installed_order = [
                dyn_map[k] for k in sorted(dyn_map, key=lambda x: int(x) if str(x).isdigit() else 0)
            ]
            from broker.core._skill_filtering import (
                check_options_text_parity,
                option_numbering_flags,
                resolve_decision_field_is_numeric_choice,
                resolve_registry_ids,
                resolve_template_path,
            )
            try:
                pcfg = load_agent_config(getattr(self, "yaml_path", None))
                registry_ids = resolve_registry_ids(pcfg, agent_type)
                decision_is_numeric = resolve_decision_field_is_numeric_choice(pcfg, agent_type)
                template_path = resolve_template_path(pcfg, agent_type)
            except Exception as exc:  # noqa: BLE001 — re-raised with context, never swallowed
                raise RuntimeError(
                    f"Options-text parity guard cannot verify agent_type={agent_type!r} "
                    f"at render time: config resolution raised {exc!r} while a "
                    f"dynamic_skill_map was installed in order {installed_order}. "
                    f"Refusing to silently exempt an agent_type this check cannot "
                    f"resolve."
                ) from exc
            check_options_text_parity(
                agent_type=agent_type,
                installed_order=installed_order,
                registry_ids=registry_ids,
                template=template,
                template_path=template_path,
                decision_field_is_numeric_choice=decision_is_numeric,
                stable_option_ids=option_numbering_flags(pcfg)[0],
            )

        template_vars["told_rules"] = render_told_rules(
            load_agent_config(getattr(self, "yaml_path", None)), agent_type, template_vars, context)
        formatted = SafeFormatter().format(template, **template_vars)
        token_estimate = len(formatted) // 4
        if token_estimate > self.max_prompt_tokens:
            logger.warning(
                f"[Context:Warning] Prompt exceeds limit for {context.get('agent_id', 'unknown')}: "
                f"~{token_estimate} tokens (limit {self.max_prompt_tokens})"
            )
            raise RuntimeError(
                f"Prompt token estimate {token_estimate} exceeds limit {self.max_prompt_tokens}"
            )
        return formatted

    def _format_generic_section(self, title: str, data: Dict[str, Any]) -> str:
        lines = [f"### [{title}]"]

        def format_dict(d, prefix="- "):
            for k, v in d.items():
                if k in ["memory", "news", "social"]:
                    continue
                if isinstance(v, (str, int, float, bool)):
                    label = k.replace("_", " ").capitalize()
                    lines.append(f"{prefix}{label}: {v}")
                elif isinstance(v, dict):
                    format_dict(v, prefix + "  ")

        format_dict(data)

        if "news" in data:
            lines.extend([f"- {item}" for item in data["news"]])
        if "social" in data:
            lines.extend([f"- {item}" for item in data["social"]])
        if "memory" in data:
            memory_val = data["memory"]
            if isinstance(memory_val, dict) and "episodic" in memory_val:
                core = memory_val.get("core", {})
                episodic = memory_val.get("episodic", [])
                semantic = memory_val.get("semantic", [])

                if core:
                    core_val = " ".join([f"{k}={v}" for k, v in core.items()])
                    lines.append(f"  - CORE: {core_val}")
                if semantic:
                    lines.append("  - HISTORIC:")
                    lines.extend([f"    - {m}" for m in semantic])
                if episodic:
                    lines.append("  - RECENT:")
                    lines.extend([f"    - {m}" for m in episodic])
            elif isinstance(memory_val, list):
                lines.append("Recent History:")
                lines.extend([f"  - {m}" for m in memory_val])

        return "\n".join(lines)


DEFAULT_PROMPT_TEMPLATE = """[{agent_type}:{agent_name}]

STATE:{state}
OBS:{perception}
MEM:{memory}
OBJ:{objectives}
ACT:{skills}

OUTPUT:
INTERPRET:[1-line summary of your situation]
DECIDE:[action] ADJ:[0-0.15] REASON:[1-line]"""


# TieredContextBuilder's own no-template fallback (used inside
# format_prompt below when self.prompt_templates has no entry for the
# agent_type). Promoted to a module-level constant so
# broker/core/_skill_filtering.py's options-text
# parity guard can IMPORT this exact string when evaluating what will
# really render for a TieredContextBuilder with no registered template,
# instead of hand-typing a second copy that could silently drift from
# this one.
TIERED_DEFAULT_PROMPT_TEMPLATE = (
    "{system_prompt}\n\n{institutional_section}\n\n{global_section}\n\n"
    "{priority_section}\n\n{personal_section}\n\n{local_section}\n\n"
    "### [AVAILABLE OPTIONS]\n{options_text}"
)


VERBOSE_PROMPT_TEMPLATE = """You are {agent_name}, a {agent_type} agent.

=== STATE (0-1) ===
{state}

=== OBSERVATIONS ===
{perception}

=== MEMORY ===
{memory}

=== OBJECTIVES ===
{objectives}

=== ACTIONS ===
{skills}

DECIDE: action, adjustment(0.00-0.15), justification
"""


def create_context_builder(
    agents: Dict[str, Any],
    environment: Dict[str, float] = None,
    custom_templates: Dict[str, str] = None,
    load_yaml: bool = True,
    yaml_path: str = None,
    memory_engine: Optional[MemoryEngine] = None,
    semantic_thresholds: tuple = (0.3, 0.7),
    hub: Optional["InteractionHub"] = None,
    max_prompt_tokens: int = 16384,
) -> "BaseAgentContextBuilder":
    templates = {}

    if load_yaml:
        templates = load_prompt_templates(yaml_path)

    if custom_templates:
        templates.update(custom_templates)

    if hub:
        return TieredContextBuilder(
            agents=agents,
            hub=hub,
            prompt_templates=templates,
            memory_engine=memory_engine,
            yaml_path=yaml_path,
            max_prompt_tokens=max_prompt_tokens,
        )

    return BaseAgentContextBuilder(
        agents=agents,
        environment=environment,
        prompt_templates=templates,
        memory_engine=memory_engine,
        semantic_thresholds=semantic_thresholds,
        yaml_path=yaml_path,
        max_prompt_tokens=max_prompt_tokens,
    )


def load_prompt_templates(yaml_path: str = None) -> Dict[str, str]:
    import yaml
    from pathlib import Path

    if yaml_path is None:
        yaml_path = Path(__file__).parent / "prompt_templates.yaml"

    yaml_dir = Path(yaml_path).parent

    try:
        with open(yaml_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        templates = {}
        for key, value in data.items():
            if isinstance(value, dict):
                if "prompt_template" in value:
                    templates[key] = value["prompt_template"]
                elif "prompt_template_file" in value:
                    # Load template from external file (relative to YAML dir)
                    file_ref = value["prompt_template_file"]
                    file_path = yaml_dir / file_ref if not Path(file_ref).is_absolute() else Path(file_ref)
                    try:
                        with open(file_path, "r", encoding="utf-8") as tf:
                            templates[key] = tf.read()
                    except FileNotFoundError:
                        logger.warning(f"[PromptLoader] Template file not found: {file_path}")
                elif "template" in value:
                    templates[key] = value["template"]
            elif isinstance(value, str):
                templates[key] = value

        return templates
    except FileNotFoundError:
        return {}
