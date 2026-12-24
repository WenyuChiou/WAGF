"""Opt-in stable numeric option IDs remain tied to registry positions."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from broker.core._skill_filtering import (
    SkillFilterMixin,
    assert_rendered_prompt_shows_options,
)
from broker.core._retry_loop import RetryMixin
from broker.core.experiment_runner import ExperimentRunner
from broker.components.context.tiered import TieredContextBuilder
from broker.components.response_format import ResponseFormatBuilder
from broker.interfaces.skill_types import ValidationResult
from broker.utils.agent_config import AgentTypeConfig
from broker.utils.parsing.unified_adapter import UnifiedAdapter


class _Skill:
    def __init__(self, skill_id: str):
        self.description = skill_id.replace("_", " ").title()


class _Registry:
    def get(self, skill_id: str):
        return _Skill(skill_id)


class _Config:
    def __init__(self, stable: bool):
        self._config = {
            "global_config": {"governance": {"stable_option_ids": stable}},
            "farmer": {
                "actions": [
                    {"id": "increase"},
                    {"id": "keep"},
                    {"id": "decrease"},
                ]
            },
        }

    def get_base_type(self, agent_type: str) -> str:
        return agent_type

    def get(self, agent_type: str) -> Dict[str, Any]:
        return self._config.get(agent_type, {})

    def get_shared(self, key: str, default=None):
        return default


class _ContextBuilder:
    prompt_templates = {"farmer": "Options:\n{options_text}\nChoose {valid_choices_text}"}


class _Engine(SkillFilterMixin):
    def __init__(self, stable: bool):
        self.config = _Config(stable)
        self.skill_registry = _Registry()
        self.context_builder = _ContextBuilder()


def _inject(stable: bool, skills: List[str]) -> Dict[str, Any]:
    context: Dict[str, Any] = {"personal": {}}
    _Engine(stable)._inject_options_text(context, skills, agent_type="farmer")
    return context["personal"]


def test_default_off_filtered_menu_is_byte_identical() -> None:
    personal = _inject(False, ["keep", "decrease"])
    assert personal == {
        "options_text": "1. Keep\n2. Decrease",
        "valid_choices_text": "1, or 2",
        "dynamic_skill_map": {"1": "keep", "2": "decrease"},
    }


@pytest.mark.parametrize(
    ("skills", "expected_text", "expected_choices", "expected_map"),
    [
        (["keep"], "2. Keep", "2", {"2": "keep"}),
        (
            ["keep", "decrease"],
            "2. Keep\n3. Decrease",
            "2 or 3",
            {"2": "keep", "3": "decrease"},
        ),
        (
            ["increase", "keep", "decrease"],
            "1. Increase\n2. Keep\n3. Decrease",
            "1, 2, or 3",
            {"1": "increase", "2": "keep", "3": "decrease"},
        ),
    ],
)
def test_stable_ids_cover_sparse_single_multiple_and_full_menus(
    skills, expected_text, expected_choices, expected_map,
) -> None:
    personal = _inject(True, skills)
    assert personal["options_text"] == expected_text
    assert personal["valid_choices_text"] == expected_choices
    assert personal["dynamic_skill_map"] == expected_map


def test_sparse_stable_ids_pass_post_render_guard() -> None:
    personal = _inject(True, ["keep", "decrease"])
    rendered = f"Options:\n{personal['options_text']}\nChoose {personal['valid_choices_text']}"
    assert_rendered_prompt_shows_options(
        "farmer", rendered, personal["dynamic_skill_map"], personal["options_text"],
        stable_option_ids=True,
    )


@pytest.mark.parametrize("skills,renumbered", [
    (["keep"], "1. Keep"),
    (["keep", "decrease"], "1. Keep\n2. Decrease"),
])
def test_post_render_guard_rejects_renumbered_stable_menu(skills, renumbered):
    personal = _inject(True, skills)
    with pytest.raises(RuntimeError, match="numbered stable options"):
        assert_rendered_prompt_shows_options(
            "farmer", renumbered, personal["dynamic_skill_map"], personal["options_text"],
            stable_option_ids=True,
        )


def test_sparse_choices_flow_into_response_format_and_retry_feedback() -> None:
    response_format = ResponseFormatBuilder(
        {"response_format": {"fields": [{"key": "decision", "type": "choice"}]}},
        {},
    ).build(valid_choices_text="2 or 3")
    assert "Numeric ID, choose ONE from: 2 or 3" in response_format

    class _RetryConfig:
        @staticmethod
        def get_skill_map(agent_type, context):
            return context["personal"]["dynamic_skill_map"]

    retry = RetryMixin()
    retry.config = _RetryConfig()
    line = retry._format_feasible_line(
        ["decrease"],
        "farmer",
        {"personal": {"dynamic_skill_map": {"2": "keep", "3": "decrease"}}},
    )
    assert line == "Actions that pass every rule in this decision: 3 (decrease)."


def test_parser_decodes_offered_three_and_rejects_missing_one(tmp_path) -> None:
    path = tmp_path / "agent_types.yaml"
    path.write_text(
        """global_config:
  governance:
    stable_option_ids: true
farmer:
  actions:
    - {id: increase, aliases: []}
    - {id: keep, aliases: []}
    - {id: decrease, aliases: []}
  parsing:
    strict_mode: true
    decision_keywords: [decision]
""",
        encoding="utf-8",
    )
    adapter = UnifiedAdapter(agent_type="farmer", config_path=str(path))
    context = {
        "agent_id": "f1",
        "agent_type": "farmer",
        "personal": {"dynamic_skill_map": {"2": "keep", "3": "decrease"}},
    }
    assert adapter.parse_output('{"decision": 3}', context).skill_name == "decrease"
    assert adapter.parse_output('{"decision": 1}', context) is None


def test_config_load_rejects_stable_ids_with_shuffle(tmp_path) -> None:
    path = tmp_path / "agent_types.yaml"
    path.write_text(
        """global_config:
  governance:
    stable_option_ids: true
    shuffle_options: true
farmer:
  actions:
    - {id: keep, aliases: []}
""",
        encoding="utf-8",
    )
    with pytest.raises(
        ValueError,
        match=r"stable_option_ids cannot be combined.*shuffle_options",
    ):
        AgentTypeConfig.load(str(path), force_reload=True)


def test_config_load_rejects_a_value_that_is_not_true_or_false(tmp_path) -> None:
    path = tmp_path / "agent_types.yaml"
    path.write_text(
        'global_config:\n  governance:\n    stable_option_ids: "false"\n'
        "farmer:\n  actions:\n    - {id: keep, aliases: []}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="stable_option_ids must be true or false"):
        AgentTypeConfig.load(str(path), force_reload=True)


# ---------------------------------------------------------------------------
# a decision that is not on the menu is rejected, never replaced
# ---------------------------------------------------------------------------
_PARSER_YAML = """global_config:
  governance:
    stable_option_ids: {stable}
farmer:
  actions:
    - {{id: increase_demand, aliases: [INC]}}
    - {{id: maintain_demand, aliases: [KEEP]}}
    - {{id: decrease_demand, aliases: [DEC]}}
  parsing:
    strict_mode: true
    decision_keywords: [decision, choice, action]
    constructs:
      SUPPLY_LABEL: {{keywords: [supply], regex: "(VL|L|M|H|VH)"}}
"""
_SPARSE = {"2": "maintain_demand", "3": "decrease_demand"}


def _adapter(tmp_path, stable: bool) -> UnifiedAdapter:
    path = tmp_path / f"agent_types_{stable}.yaml"
    path.write_text(_PARSER_YAML.format(stable=str(stable).lower()), encoding="utf-8")
    return UnifiedAdapter(agent_type="farmer", config_path=str(path))


def _reply(decision, reasoning="I have 3 years left and 2 wells.", tail="", broken=False) -> str:
    text = json.dumps({"reasoning": reasoning, "supply": "M", "decision": decision})
    return f"<<<DECISION_START>>>\n{text[:-1] if broken else text}{tail}\n<<<DECISION_END>>>"


def _parse(adapter, raw, attempt, menu=None):
    return adapter.parse_output(raw, {
        "agent_id": "f1", "agent_type": "farmer", "retry_attempt": attempt,
        "personal": {"dynamic_skill_map": dict(menu or _SPARSE)},
    })


_LABELS = '"reasoning": "I have 3 years left, decision: 3 or so.", "supply": "M"'


def _block(body: str) -> str:
    return f"<<<DECISION_START>>>\n{body}\n<<<DECISION_END>>>"


@pytest.mark.parametrize("attempt", [0, 1], ids=["first", "retry"])
@pytest.mark.parametrize("raw", [
    # a number that is not on the menu
    _reply(1), _reply("1"), _reply(13), _reply("12"), _reply(0), _reply(-2), _reply(1.5), _reply(2.5),
    _reply("2.5"), _reply(1, "No digits here."), '{"decision": 1}',
    # a value that is not just one option number
    _reply("Option 1"), _reply("1. Increase your request to about 23,000 acre-ft"),
    _reply("I choose option 3 because I cannot maintain demand."), _reply("2 or 3"), _reply("2, or 3"),
    _reply("2, 3"), _reply("3 years"), _reply("2. Keep your request"), _reply("increase demand"),
    _reply("maintain_demand"), _reply("INC"), _reply([1]), _reply([2, 3]), _reply([3]), _reply({}),
    _reply({"id": 1}), _reply({"choice": 2, "id": 3}), _reply(True), _reply(""),
    # two decisions that differ
    _block('{"decision": 2, "decision": 3}'), _block('{"decision": 2, "Choice": 3}'),
    _block('{"decision": 2, "decision": null}'),
])
def test_a_decision_that_is_not_an_offered_option_is_rejected(tmp_path, raw, attempt):
    adapter = _adapter(tmp_path, stable=True)
    assert _parse(adapter, raw, attempt) is None
    (warning,) = adapter.last_parse_warnings
    assert warning.startswith(f"attempt {attempt}: STABLE_OPTION_IDS: The decision ")
    assert warning.endswith(" is not one of the option numbers offered. Set the decision to 2 or 3.")
    adapter.last_parse_warnings = []


@pytest.mark.parametrize("attempt", [0, 1], ids=["first", "retry"])
@pytest.mark.parametrize("raw", [
    _block("{" + _LABELS + "}"), _block("{" + _LABELS + "}\nDecision: 2"), _reply(None),
    _block('{"reasoning": "The last record said \'decision\': 3.", "supply": "M"}'),
    _block('{"supply": {"decision": 3}, "reasoning": "M"}'),
    # JSON that does not parse
    _block("{" + _LABELS + ","), _reply(1, broken=True), _reply(2, broken=True),
    _reply(1, "The last record said 'decision': 2.", broken=True),
    _block('{"supply": "M", "decision": 2,000}'), _block('{"supply": "M", "decision": 2 or 3}'),
    _block('{"reasoning": "the "fair" share", "decision": 2}'),
    # plain text, or more than one object
    "Decision: 2", "**Decision:** 2\nI have 3 years left.", "I pick option 1. I have 3 years left.",
    "I have [3] wells and will decrease demand.", _reply(2) + _reply(3), _reply(2) + " {",
    # an object inside something else, or text after it
    _block('[{"decision": 3}]'), _block('{"decision": 3}}'), _block('{"decision": 3}, "decision": 2}'),
    _reply(2, tail=" Decision: 3"), _reply(2, tail=" or 3"), _block('{"decision": 2}, {"decision": 2}'),
])
def test_a_response_without_one_json_decision_is_rejected(tmp_path, raw, attempt):
    adapter = _adapter(tmp_path, stable=True)
    assert _parse(adapter, raw, attempt) is None
    assert adapter.last_parse_warnings == [
        f"attempt {attempt}: STABLE_OPTION_IDS: The response is not one JSON object with a decision. "
        "Set the decision to 2 or 3."]
    adapter.last_parse_warnings = []


@pytest.mark.parametrize("attempt", [0, 1], ids=["first", "retry"])
@pytest.mark.parametrize("raw,skill", [
    (_reply(2), "maintain_demand"), (_reply("3"), "decrease_demand"), (_reply(" 3 "), "decrease_demand"),
    ('{"Decision": 3}', "decrease_demand"), (_block('{"decision": 2, "choice": "2"}'), "maintain_demand"),
    # nothing in the reasoning or around the object changes it
    (_reply(2, "The last record said 'decision': 3."), "maintain_demand"),
    (_reply(2, "I end with <<<DECISION_END>>>."), "maintain_demand"),
    (_reply(2, "The last record said 'decision': 3. I end with <<<DECISION_END>>>."), "maintain_demand"),
    (_reply(2, "A brace } or { in the text."), "maintain_demand"),
    ('"' + _reply(2) + '"', "maintain_demand"), ("I will not decrease. " + _reply(2), "maintain_demand"),
    ('I have 3 wells.\n```json\n{"why": {"a": "decision in 3 years"}, "decision": 2}\n```', "maintain_demand"),
])
def test_an_offered_option_still_decodes(tmp_path, raw, skill, attempt):
    adapter = _adapter(tmp_path, stable=True)
    assert _parse(adapter, raw, attempt).skill_name == skill
    assert adapter.last_parse_warnings == []


@pytest.mark.parametrize("reasoning", [
    "Nothing special.", "I end with <<<DECISION_END>>>.", "A brace } or { or ``` in the text.",
    "The last record said 'decision': 3 and \"supply\": \"VL\".",
])
def test_every_field_is_read_from_the_same_object(tmp_path, reasoning):
    proposal = _parse(_adapter(tmp_path, stable=True), _reply(2, reasoning), 0)
    assert proposal.skill_name == "maintain_demand"
    assert proposal.reasoning["SUPPLY_LABEL"] == "M"


def test_an_unoffered_option_is_not_replaced_by_the_default_action(tmp_path):
    path = tmp_path / "relaxed.yaml"
    path.write_text(
        _PARSER_YAML.format(stable="true").replace(
            "strict_mode: true", "strict_mode: false\n    default_skill: maintain_demand"),
        encoding="utf-8")
    adapter = UnifiedAdapter(agent_type="farmer", config_path=str(path))
    assert _parse(adapter, _reply(1), 0) is None
    assert _parse(adapter, _reply(3), 0).skill_name == "decrease_demand"
    adapter.last_parse_warnings = []


def test_full_menu_still_accepts_option_one(tmp_path):
    adapter = _adapter(tmp_path, stable=True)
    full = {"1": "increase_demand", **_SPARSE}
    assert _parse(adapter, _reply(1), 0, menu=full).skill_name == "increase_demand"


@pytest.mark.parametrize("raw,skill", [
    (_reply(1), "decrease_demand"), (_reply("12"), "maintain_demand"),
    (_reply("1. Increase your request to about 23,000 acre-ft"), "maintain_demand"),
])
def test_without_the_setting_the_recovery_layers_are_unchanged(tmp_path, raw, skill):
    adapter = _adapter(tmp_path, stable=False)
    assert _parse(adapter, raw, 0).skill_name == skill
    assert adapter.last_parse_warnings == []


class _Auditor:
    def __getattr__(self, _name):
        return lambda *args, **kwargs: None


class _RetryHost(RetryMixin):
    max_retries = 3
    max_reports = 3

    def __init__(self, adapter):
        self.model_adapter = adapter
        self.auditor = _Auditor()
        self.config = adapter.agent_config

    def _run_validators(self, proposal, context):
        return [ValidationResult(valid=True, validator_name="ok")]


def test_format_retry_says_the_choice_is_not_offered(tmp_path):
    host = _RetryHost(_adapter(tmp_path, stable=True))
    replies, prompts = [_reply(1), _reply(2)], []
    proposal, _raw, retries, _stats = host._invoke_llm_with_retries(
        "the prompt", lambda p: prompts.append(p) or replies[len(prompts) - 1],
        {"personal": {"dynamic_skill_map": dict(_SPARSE)}}, "f1", "farmer", {"current_year": 1},
    )
    assert retries == 1 and proposal.skill_name == "maintain_demand"
    assert prompts[0] == "the prompt"
    assert ("The decision '1' is not one of the option numbers offered. "
            "Set the decision to 2 or 3.") in prompts[1]
    assert "unparsable" not in prompts[1]
    assert proposal.parsing_warnings[0].startswith("attempt 0: STABLE_OPTION_IDS: ")


@pytest.mark.parametrize("stable,answer", [(False, 2019), (True, 2)])
def test_the_mock_reads_the_option_lines_only_with_the_setting(stable, answer):
    """``ExperimentRunner`` turns it on with stable_option_ids; every other mock run answers as before."""
    runner = ExperimentRunner.__new__(ExperimentRunner)
    runner._llm_cache = {}
    runner.config = SimpleNamespace(model="mock", verbose=False)
    runner.broker = SimpleNamespace(config=SimpleNamespace(
        _config={"global_config": {"governance": {"stable_option_ids": stable}}},
        get_llm_params=lambda agent_type: {}))
    content, _stats = runner.get_llm_invoke("farmer")(
        "It is now the year 2019. You farm.\n2. Keep your request\n3. Decrease your request")
    assert json.loads(content) == {"decision": answer}
    assert runner._llm_resolved_params["farmer"]["model"] == "mock"


def test_rule_retry_does_not_execute_a_replaced_choice(tmp_path):
    host = _RetryHost(_adapter(tmp_path, stable=True))
    replies, calls = [_reply(1), _reply(3)], []
    blocked = [ValidationResult(valid=False, validator_name="rule", errors=["blocked"],
                                metadata={"rules_hit": ["r1"], "deterministic": False})]
    skills = []
    result = host._governance_retry_loop(
        all_valid=False, skill_proposal=_parse(host.model_adapter, _reply(3), 0),
        validation_results=blocked, all_validation_history=list(blocked), validation_context={},
        prompt="the prompt", llm_invoke=lambda p: calls.append(p) or replies[len(calls) - 1],
        context={"personal": {"dynamic_skill_map": dict(_SPARSE)}}, agent_id="f1",
        agent_type="farmer", env_context={"current_year": 1}, raw_output="",
        total_llm_stats={"llm_retries": 0, "llm_success": False}, attempt_skills=skills,
    )
    assert skills == [None, "decrease_demand"]
    assert "Your answer could not be read" in calls[1]  # the usual format message
    assert result[0].skill_name == "decrease_demand" and result[4] is True


# ---------------------------------------------------------------------------
# TieredContextBuilder numbers the menu itself when the engine did not
# ---------------------------------------------------------------------------
def _fallback_prompt(tmp_path, stable, **context):
    class _Agent:
        @staticmethod
        def get_available_skills():
            return ["maintain_demand", "decrease_demand"]

    path = tmp_path / "agent_types.yaml"
    path.write_text(_PARSER_YAML.format(stable=str(stable).lower()), encoding="utf-8")
    builder = TieredContextBuilder(
        agents={"f1": _Agent()}, hub=None, yaml_path=str(path),
        prompt_templates={"farmer": "{options_text} / {valid_choices_text}"})
    context = {"personal": {"id": "f1"}, "agent_type": "farmer", **context}
    return builder.format_prompt(context), context["personal"]["dynamic_skill_map"]


@pytest.mark.parametrize("stable,text,menu", [
    (True, "2. maintain_demand\n3. decrease_demand / 2 or 3", _SPARSE),
    (False, "1. maintain_demand\n2. decrease_demand / 1, or 2",
     {"1": "maintain_demand", "2": "decrease_demand"}),
])
def test_context_builder_fallback_numbers_the_menu_the_same_way(tmp_path, stable, text, menu):
    prompt, shown = _fallback_prompt(tmp_path, stable)
    assert prompt.strip() == text and shown == menu


def test_context_builder_fallback_refuses_stable_ids_with_shuffling(tmp_path):
    with pytest.raises(ValueError, match="cannot be combined with TieredContextBuilder"):
        _fallback_prompt(tmp_path, True, _shuffle_skills=True)
