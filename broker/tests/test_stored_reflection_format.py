"""Stored reflection compatibility and shipped one-agent configuration contracts."""
from pathlib import Path

import pytest
import yaml

from broker.components.cognitive.reflection import (
    LEGACY_STORED_REFLECTION_LABELS,
    STORED_REFLECTION_LABEL,
    ReflectionEngine,
    compose_lesson_with_facts,
    split_stored_reflection,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = [
    "examples/single_agent/agent_types.yaml",
    "examples/irrigation_abm/config/agent_types.yaml",
    "examples/irrigation_abm/config_variants/simple/agent_types.yaml",
]


def test_composed_reflection_uses_neutral_label_and_preserves_answer():
    facts, answer = "Year 1: an outcome.", "I should keep watching."
    stored = compose_lesson_with_facts([facts], answer)
    assert stored == f"{facts} My thoughts: {answer}"
    assert STORED_REFLECTION_LABEL == "My thoughts:"
    assert LEGACY_STORED_REFLECTION_LABELS == ("Looking back:", "Lesson:")
    assert split_stored_reflection(stored) == (facts, answer)
    assert compose_lesson_with_facts([], answer) == answer


@pytest.mark.parametrize("label", ["Lesson:", "Looking back:", "My thoughts:"])
def test_split_accepts_every_label_and_preserves_later_labels(label):
    answer = "I should keep watching. Lesson: stay cautious. Looking back: I agree. My thoughts: same."
    assert split_stored_reflection(f"Year 1: an outcome. {label} {answer}") == (
        "Year 1: an outcome.", answer)


def test_an_answer_that_opens_like_the_question_is_not_stored_with_a_doubled_label():
    # gemma3:4b opens most answers with "Looking back," (the reflection question
    # says "Look back on your recent years."); the stored text must not repeat it.
    answer = "Looking back, my home has not flooded yet."
    stored = compose_lesson_with_facts(["Year 1: no flood."], answer)
    assert "Looking back: Looking back" not in stored
    assert not STORED_REFLECTION_LABEL.lower().startswith("look")
    assert split_stored_reflection(stored) == ("Year 1: no flood.", answer)


@pytest.mark.parametrize("answer", ["I should keep watching.", ""])
def test_unlabelled_text_is_an_answer_alone(answer):
    assert split_stored_reflection(answer) == ("", answer)


@pytest.mark.parametrize("config_path", CONFIGS)
@pytest.mark.parametrize("record_lines", [None, ["Year 1: an outcome."]])
def test_shipped_config_has_one_first_person_instruction_and_no_unused_keys(config_path, record_lines):
    reflection = yaml.safe_load((ROOT / config_path).read_text(encoding="utf-8"))["global_config"]["reflection"]
    assert "first person" not in reflection["persona_instruction"]
    assert reflection["persona_instruction"].startswith("Base your answer only on the years listed above.")
    assert "method" not in reflection
    if "single_agent" in config_path:
        assert "triggers" not in reflection
    prompt = ReflectionEngine().generate_reflection_prompt_one_agent(
        "You are a water user.", [{"content": "Year 1: an outcome.", "year": 1}], 1,
        topic=reflection["topic"], persona_instruction=reflection["persona_instruction"],
        record_lines=record_lines, year_lines=True)
    assert prompt.count("first person") == 1


@pytest.mark.parametrize("label", ["Lesson:", "Looking back:", "My thoughts:"])
def test_flood_recovers_fact_years_for_every_label(label):
    from examples.single_agent.run_flood import _remembered_reflection_years

    line = ("Consolidated Reflection (written in Year 4): Year 2: an outcome. "
            f"Year 4: another outcome. {label} I recall Year 9: an imagined event.")
    ungrounded = "Consolidated Reflection (written in Year 4): I should keep watching."
    assert _remembered_reflection_years([line, ungrounded]) == [2, 4]
