"""Per-rule modes: is the agent told about a rule, and is the rule enforced?

``global_config.governance.rule_modes`` maps a YAML rule id to one of four modes::

    off                 not told, not enforced
    told                told in the prompt, not enforced
    checked             enforced, not told (the default)
    told_and_checked    told in the prompt and enforced

A rule that is not enforced (``off`` / ``told``) is still evaluated and recorded,
so the four modes can be compared on the same count of broken rules. A rule that
is told needs a ``tell:`` sentence; its ``{name}`` fields are filled from the same
values the prompt template sees, and the sentences go where the template has
``{told_rules}``.

Only YAML ``thinking_rules`` and ``identity_rules`` have modes. A check written in
Python (a custom or physical validator) is not switched by this setting.
"""
from __future__ import annotations

import string
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Tuple

RULE_MODES = ("off", "told", "checked", "told_and_checked")
UNENFORCED_MODES = frozenset({"off", "told"})
TOLD_MODES = frozenset({"told", "told_and_checked"})

TOLD_RULES_PLACEHOLDER = "told_rules"
# Where a prompt builder leaves the text it rendered, for the engine's check
# that the prompt the model receives really contains it.
TOLD_RULES_CONTEXT_KEY = "_told_rules_text"


class ToldRuleError(ValueError):
    """A rule set to be told cannot be stated in this prompt. Stops the run."""


def parse_rule_modes(raw: Any) -> Dict[str, str]:
    """``rule_modes`` as ``{rule id: mode}``. Raises on anything else."""
    where = "global_config.governance.rule_modes"
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must map rule ids to modes, got {type(raw).__name__}")
    modes: Dict[str, str] = {}
    for rule_id, value in raw.items():
        # YAML 1.1 reads an unquoted `off` as the boolean false.
        mode = "off" if value is False else value
        if mode not in RULE_MODES:
            raise ValueError(
                f"{where}: {rule_id!r} has mode {value!r}; use one of {list(RULE_MODES)}"
            )
        modes[str(rule_id)] = mode
    return modes


def enforced_rule_ids(manifest: Mapping[str, Any], agent_type: str) -> FrozenSet[str]:
    """The YAML rules a finished run enforced for ``agent_type``, by its manifest.

    The manifest lists every rule of the active profile, also those set to ``off`` or
    ``told`` and those that ``governance.advise`` turned into advice. A run from before
    ``rule_modes`` has no modes: all its other rules were checked.
    """
    modes = manifest.get("rule_modes_resolved") or {}
    advised = (manifest.get("advise_spec_resolved") or {}).get("rule_ids", [])
    return frozenset(
        rule for key in ("identity_rules_resolved", "thinking_rules_resolved")
        for rule in manifest[key][agent_type]
        if modes.get(rule) not in UNENFORCED_MODES and rule not in advised)


def tell_fields(rule_id: str, tell: Any) -> List[str]:
    """Names a ``tell:`` sentence reads. Raises when the sentence is unusable."""
    if not isinstance(tell, str) or not tell.strip():
        raise ValueError(
            f"rule {rule_id!r} is told to the agent but has no `tell:` sentence"
        )
    try:
        fields = [name for _, name, _, _ in string.Formatter().parse(tell) if name is not None]
    except ValueError as exc:
        raise ValueError(f"rule {rule_id!r}: `tell:` is not a valid template: {exc}") from exc
    bad = [name for name in fields if not name.isidentifier()]
    if bad:
        raise ValueError(
            f"rule {rule_id!r}: `tell:` may only use plain {{name}} fields, got {bad}"
        )
    return fields


def told_rules_text(told: Iterable[Tuple[str, str]], values: Mapping[str, Any]) -> str:
    """One line per told rule, filled from ``values``.

    A missing value raises: a rule stated as "[N/A]" was not told.
    """
    lines = []
    for rule_id, tell in told:
        missing = [n for n in tell_fields(rule_id, tell) if values.get(n) is None]
        if missing:
            raise ToldRuleError(
                f"rule {rule_id!r}: `tell:` uses {missing}, which this agent's prompt "
                "values do not have"
            )
        try:
            lines.append(tell.strip().format(**{str(k): v for k, v in values.items()}))
        except (ValueError, TypeError) as exc:
            raise ToldRuleError(f"rule {rule_id!r}: `tell:` could not be filled: {exc}") from exc
    return "\n".join(lines)


def render_told_rules(
    config: Any, agent_type: str, values: Mapping[str, Any], context: Dict[str, Any]
) -> str:
    """The ``{told_rules}`` value for one prompt ("" when no rule is told)."""
    text = told_rules_text(config.get_told_rules(agent_type), values)
    if text:
        context[TOLD_RULES_CONTEXT_KEY] = text
    return text


def assert_told_rules_in_prompt(
    config: Any, agent_type: str, context: Mapping[str, Any], prompt: str
) -> None:
    """Refuse to call the model when a rule set to be told is not in its prompt."""
    told = config.get_told_rules(agent_type)
    if not told:
        return
    text = context.get(TOLD_RULES_CONTEXT_KEY)
    if not text or text not in prompt:
        raise ToldRuleError(
            f"rules {[rule_id for rule_id, _ in told]} are set to be told to "
            f"{agent_type!r}, but the prompt does not state them. Put "
            f"{{{TOLD_RULES_PLACEHOLDER}}} in the prompt template, and load the prompt "
            "builder from the same YAML file as the rules."
        )
