"""The framework rule ``grounded_reflection_input`` gives the same reflection
input as flood's own ``FinalParityHook._grounded_reflection`` (2026-11-29).

Flood's code is frozen; this test only compares. For each scenario the
fixtures of ``test_flood_reflection.py`` drive flood's hook, the ``items`` it
hands to ``generate_reflection_prompt_one_agent`` are captured, and the
framework function is called with flood's own helpers as callbacks
(``flood_year_line``, ``flood_fact_line``, ``_remembered_reflection_years``
and the event-line to year map of ``_flood_year_record``). The two lists must
be identical."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from broker.components.cognitive.reflection import grounded_reflection_input

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_flood_reflection as tfr  # noqa: E402

from examples.single_agent.flood_reflection import FloodYear  # noqa: E402


def _flood_year(record, y):
    r = record[y]
    return FloodYear(year=y, flood=r["flood"], damaged=r["damaged"],
                     elevated=r["elevated"], insured=r["insured"], event_line=r["event_line"])


def _framework_items(rf, memory, agent, record, year):
    """What ``grounded_reflection_input`` returns for the decision memory flood reads."""
    # The decision memory, read as flood's hook reads it.
    if hasattr(memory, "retrieve_content_only"):
        lines = memory.retrieve_content_only(agent, top_k=5)
    else:
        lines = rf._memory_texts(memory.retrieve(agent, top_k=5))
    event_year = {str(r["event_line"]): y for y, r in record.items()}

    def _is_reflection(item):
        return bool(rf._STORED_REFLECTION.match(str(item)))

    return grounded_reflection_input(
        lines,
        year_just_ended=year,
        shown_year=lambda text: event_year.get(text),
        fact_years=lambda text: rf._remembered_reflection_years([text]),
        is_reflection=_is_reflection,
        shown_line=lambda y: rf.flood_year_line(_flood_year(record, y)),
        carried_line=lambda y: rf.flood_fact_line(_flood_year(record, y)),
    )


def _flood_items(captured):
    return captured["calls"][-1]["candidates"][0]["memories"]


def _reflect_and_compare(rf, hook, memory, agent, records, captured, year):
    """Run flood's reflection for ``year``; return (flood items, framework
    items). The framework input is computed from the memory BEFORE the call,
    because a stored reflection replaces the earlier one in the engine."""
    framework = _framework_items(rf, memory, agent, records, year)
    tfr._reflect(hook, year)
    return _flood_items(captured), framework


def _stored_reflection(record, years):
    facts = " ".join(tfr.fact_line(_flood_year(record, y)) for y in years)
    return ("Consolidated Reflection (written in Year 5): " + facts +
            " Lesson: Protecting my home early matters.")


def test_parity_carried_year_that_is_no_longer_in_the_decision_memory(tmp_path, monkeypatch):
    records = tfr._records({4})
    rf, hook, memory, agent, captured = tfr._reflection_harness(tmp_path, monkeypatch, records)
    tfr._add_realistic_year(memory, records, 4, 5)
    memory.add_memory("A", _stored_reflection(records, [4, 5]), {"type": "reflection"})
    tfr._add_realistic_year(memory, records, 5, 3)
    tfr._add_realistic_year(memory, records, 6, 4)
    flood, framework = _reflect_and_compare(rf, hook, memory, agent, records, captured, 6)
    assert [i["year"] for i in flood] == [4, 5, 6]          # year 4 is carried, not shown
    assert flood[0]["content"] == tfr.fact_line(_flood_year(records, 4))
    assert framework == flood


def test_parity_year_one_damage_from_the_significant_slot(tmp_path, monkeypatch):
    records = tfr._records({1})
    memory = tfr._memory_5_2_1()
    rf, hook, _m, agent, captured = tfr._reflection_harness(
        tmp_path, monkeypatch, records, memory=memory)
    for year, line_count in ((1, 3), (2, 4), (3, 5), (4, 3), (5, 4), (6, 5)):
        lines = [records[year]["event_line"]]
        lines.extend(f"Year {year}: I observe {i}% of my neighbors have elevated homes."
                     for i in range(1, line_count))
        for line in lines:
            tfr._add_event(memory, year, line)
    flood, framework = _reflect_and_compare(rf, hook, memory, agent, records, captured, 6)
    assert [i["year"] for i in flood] == [1, 6]
    assert framework == flood


def test_parity_no_damage_names_only_the_years_shown_and_the_year_just_ended(tmp_path, monkeypatch):
    records = tfr._records()
    rf, hook, memory, agent, captured = tfr._reflection_harness(tmp_path, monkeypatch, records)
    memory.add_memory("A", _stored_reflection(records, [5]), {"type": "reflection"})
    tfr._add_realistic_year(memory, records, 6, 3)
    flood, framework = _reflect_and_compare(rf, hook, memory, agent, records, captured, 6)
    assert [i["year"] for i in flood] == [5, 6]
    assert framework == flood


def test_parity_year_just_ended_is_listed_once_and_new_damage_replaces_the_carried_year(
        tmp_path, monkeypatch):
    records = tfr._records({4, 5})
    rf, hook, memory, agent, captured = tfr._reflection_harness(tmp_path, monkeypatch, records)
    memory.add_memory("A", _stored_reflection(records, [4, 5]), {"type": "reflection"})
    tfr._add_realistic_year(memory, records, 6, 5)
    flood, framework = _reflect_and_compare(rf, hook, memory, agent, records, captured, 6)
    assert [i["year"] for i in flood].count(6) == 1
    assert framework == flood


@pytest.mark.parametrize("damaged", [set(), {4}, {4, 5}])
def test_parity_year_5_after_a_year_4_reflection(tmp_path, monkeypatch, damaged):
    records = tfr._records(damaged)
    rf, hook, memory, agent, captured = tfr._reflection_harness(
        tmp_path, monkeypatch, records, store=True)
    tfr._add_realistic_year(memory, records, 4, 5)
    tfr._reflect(hook, 4)                     # stores the year-4 reflection
    tfr._add_realistic_year(memory, records, 5, 3)
    flood, framework = _reflect_and_compare(rf, hook, memory, agent, records, captured, 5)
    assert framework == flood
