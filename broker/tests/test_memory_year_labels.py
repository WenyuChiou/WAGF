"""memory.year_labels: memory years shown against the current year (prereg addendum 38)."""
from types import SimpleNamespace

import pytest

from broker.components.context.providers import MemoryProvider
from broker.components.context.tiered import BaseAgentContextBuilder
from broker.components.memory.year_labels import relabel_years, relative_year_phrase

FLOOD_BLOCK = (
    "- Year 3: Got flooded with $10,000 damage on my house.\n"
    "- Year 8: No flood occurred.\n"
    "- Year 9: A flood occurred, but my house was protected by its elevation.\n"
    "- Consolidated Reflection (written in Year 8): Year 3: a flood damaged my house; at the end of "
    "the year my house was not elevated. Year 8: no flood occurred; my house was elevated. "
    "My thoughts: elevation helped."
)


def test_phrases():
    assert relative_year_phrase(9, 9) == "this year"
    assert relative_year_phrase(8, 9) == "last year"
    assert relative_year_phrase(7, 9) == "two years ago"
    assert relative_year_phrase(2009, 2019) == "ten years ago"
    assert relative_year_phrase(2004, 2019) == "15 years ago"
    assert relative_year_phrase(10, 9) is None


def test_relative_flood_block():
    assert relabel_years(FLOOD_BLOCK, 9, "relative") == (
        "- Six years ago: Got flooded with $10,000 damage on my house.\n"
        "- Last year: No flood occurred.\n"
        "- This year: A flood occurred, but my house was protected by its elevation.\n"
        "- Consolidated Reflection (written last year): Six years ago: a flood damaged my house; at the "
        "end of the year my house was not elevated. Last year: no flood occurred; my house was elevated. "
        "My thoughts: elevation helped."
    )


def test_relative_with_year_and_indented_bullets():
    text = "RECENT:\n  - Year 2022: Action carried out: maintain demand.\n- Note (written in Year 2021): x"
    assert relabel_years(text, 2023, "relative_with_year") == (
        "RECENT:\n  - Last year (2022): Action carried out: maintain demand.\n"
        "- Note (written two years ago, in 2021): x"
    )


def test_absolute_and_untouched_tokens():
    assert relabel_years(FLOOD_BLOCK, 9, "absolute") == FLOOD_BLOCK
    # a later year, and "Year N" not at a label position, stay as they are
    text = "- Year 10: later.\n- I recall Year 3: odd placement"
    assert relabel_years(text, 9, "relative") == text


def test_unknown_style_and_missing_year():
    with pytest.raises(ValueError, match="year_labels"):
        relabel_years(FLOOD_BLOCK, 9, "calendar")
    with pytest.raises(ValueError, match="current year is not known"):
        relabel_years(FLOOD_BLOCK, None, "relative")
    assert relabel_years("- Some residents reported delays", None, "relative") == (
        "- Some residents reported delays")


class _Engine:
    def retrieve(self, agent, **kwargs):
        return [{"content": "Year 4: Got flooded with $10,000 damage on my house."}]


def _agent(memory_config):
    return SimpleNamespace(id="a1", memory_config=memory_config)


def test_provider_sets_context_only_when_asked():
    prov = MemoryProvider(_Engine())
    ctx = {}
    prov.provide("a1", {"a1": _agent({})}, ctx, env_context={"current_year": 4})
    assert "memory_year_labels" not in ctx and "memory_current_year" not in ctx

    ctx = {}
    prov.provide("a1", {"a1": _agent({"year_labels": "relative"})}, ctx, env_context={"current_year": 4})
    assert ctx["memory_year_labels"] == "relative" and ctx["memory_current_year"] == 4

    ctx = {}
    cfg = {"year_labels": "relative_with_year", "year_labels_env_key": "year"}
    prov.provide("a1", {"a1": _agent(cfg)}, ctx, env_context={"year": 2023, "current_year": 5})
    assert ctx["memory_current_year"] == 2023

    with pytest.raises(ValueError, match="year_labels"):
        prov.provide("a1", {"a1": _agent({"year_labels": "calendar"})}, {}, env_context={})


def test_builder_relabels_the_memory_block():
    builder = BaseAgentContextBuilder.__new__(BaseAgentContextBuilder)
    memory = [{"content": "Year 4: Got flooded with $10,000 damage on my house."},
              {"content": "Year 3: No flood occurred."}]
    plain = {"memory_display_order": "engine"}
    assert builder._format_memory_for_context(plain, memory) == (
        "- Year 4: Got flooded with $10,000 damage on my house.\n- Year 3: No flood occurred.")
    relative = {"memory_display_order": "engine", "memory_year_labels": "relative", "memory_current_year": 4}
    assert builder._format_memory_for_context(relative, memory) == (
        "- This year: Got flooded with $10,000 damage on my house.\n- Last year: No flood occurred.")


# ---------------------------------------------------------------------------
# calendar years (irrigation): "(written in 2027)" and a bare "2020:" fact label
# ---------------------------------------------------------------------------
from broker.components.memory.year_labels import restore_absolute_years  # noqa: E402

IRRIGATION_BLOCK = (
    "- Year 2020: Action carried out: maintain demand. You requested 1,853 acre-ft and received "
    "2,000 acre-ft. Shortfall: 2,000 acre-ft (7.0% unmet).\n"
    "- Year 2027: Action carried out: increase demand (by 10%). You requested 2,000: acre-ft.\n"
    "- Consolidated Reflection (written in 2027): 2020: you asked for 1,853 acre-ft, and you "
    "received 1,000 acre-ft (46.0% unmet). 2027: you asked for 2,000 acre-ft, the same as the "
    "2,000 acre-ft you received the year before, and you received 2,000 acre-ft (fully met). "
    "2031: you asked for 1,000 acre-ft. My thoughts: in 2019: I asked for more. 2021: odd."
)


def test_irrigation_block_relative_with_year():
    out = relabel_years(IRRIGATION_BLOCK, 2028, "relative_with_year")
    assert out == (
        "- Eight years ago (2020): Action carried out: maintain demand. You requested 1,853 acre-ft "
        "and received 2,000 acre-ft. Shortfall: 2,000 acre-ft (7.0% unmet).\n"
        "- Last year (2027): Action carried out: increase demand (by 10%). You requested 2,000: "
        "acre-ft.\n"
        "- Consolidated Reflection (written last year, in 2027): Eight years ago (2020): you asked "
        "for 1,853 acre-ft, and you received 1,000 acre-ft (46.0% unmet). Last year (2027): you "
        "asked for 2,000 acre-ft, the same as the 2,000 acre-ft you received the year before, and "
        "you received 2,000 acre-ft (fully met). 2031: you asked for 1,000 acre-ft. "
        "My thoughts: in 2019: I asked for more. 2021: odd."
    )


def test_model_words_on_later_lines_are_left_alone():
    block = ("- Consolidated Reflection (written in 2027): 2020: you asked for 1,000 acre-ft. "
             "My thoughts: line one.\n"
             "As I said. 2020: odd\n"
             "- Year 2027: Action carried out: maintain demand. 2026: x")
    out = relabel_years(block, 2028, "relative_with_year").split("\n")
    assert out[0].startswith("- Consolidated Reflection (written last year, in 2027): "
                             "Eight years ago (2020): you asked")
    assert out[1] == "As I said. 2020: odd"
    # the next bullet is program text again
    assert out[2] == "- Last year (2027): Action carried out: maintain demand. Two years ago (2026): x"


def test_irrigation_block_relative():
    out = relabel_years(IRRIGATION_BLOCK, 2028, "relative")
    assert "- Eight years ago: Action carried out" in out
    assert "(written last year): Eight years ago: you asked for 1,853 acre-ft" in out
    assert "Last year: you asked for 2,000 acre-ft, the same as" in out


def test_irrigation_figures_and_future_years_are_never_relabelled():
    text = ("- Year 2030: later.\n"
            "- Note (written in 2031): 2031: a later year. You received 1,853 acre-ft. 2,000: no. "
            "Shortfall: 2020 acre-ft. Flood years 1-10 stay: 3: x. 12345: y.")
    assert relabel_years(text, 2028, "relative_with_year") == text
    # a four-digit number that is not a year in 1900-2199
    assert relabel_years("- Note (written in 2027): 3000: a figure.", 2028, "relative_with_year") == (
        "- Note (written last year, in 2027): 3000: a figure.")


def test_flood_block_is_unchanged_by_the_calendar_year_rules():
    assert "(written last year)" in relabel_years(FLOOD_BLOCK, 9, "relative")
    assert restore_absolute_years(FLOOD_BLOCK) == FLOOD_BLOCK


def test_calendar_labels_need_the_current_year():
    with pytest.raises(ValueError, match="current year is not known"):
        relabel_years("- Note (written in 2027): 2020: you asked", None, "relative_with_year")


def test_lesson_marker_matches_the_stored_reflection_labels():
    from broker.components.cognitive.reflection import (
        LEGACY_STORED_REFLECTION_LABELS, STORED_REFLECTION_LABEL,
    )
    from broker.components.memory.year_labels import _LESSON_START
    for label in (STORED_REFLECTION_LABEL, *LEGACY_STORED_REFLECTION_LABELS):
        assert _LESSON_START.search(f" {label} text"), label


def test_restore_absolute_years_round_trips_the_irrigation_block():
    for current in (2028, 2040):
        out = relabel_years(IRRIGATION_BLOCK, current, "relative_with_year")
        assert restore_absolute_years(out) == IRRIGATION_BLOCK
    assert restore_absolute_years(IRRIGATION_BLOCK) == IRRIGATION_BLOCK
    assert restore_absolute_years("") == ""
