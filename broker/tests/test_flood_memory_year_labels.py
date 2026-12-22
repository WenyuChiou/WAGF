"""Flood wiring of memory.year_labels (prereg addendum 38): run_flood._apply_memory_year_labels."""
from types import SimpleNamespace

import pytest

from examples.single_agent.run_flood import FinalParityHook, _apply_memory_year_labels


def _agents(*configs):
    return {f"Agent_{i}": SimpleNamespace(memory_config=c) for i, c in enumerate(configs, 1)}


def test_default_is_absolute_and_leaves_configs_alone():
    agents = _agents({"window_size": 5}, {"window_size": 5})
    assert _apply_memory_year_labels(agents, None) == "absolute"
    assert all("year_labels" not in a.memory_config for a in agents.values())


def test_cli_relative_gives_every_household_the_label():
    shared = {"window_size": 5}
    agents = _agents(shared, shared)
    assert _apply_memory_year_labels(agents, "relative") == "relative"
    assert all(a.memory_config["year_labels"] == "relative" for a in agents.values())
    assert "year_labels" not in shared  # each household gets its own copy


def test_yaml_value_used_without_the_flag_and_mixed_values_refused():
    assert _apply_memory_year_labels(_agents({"year_labels": "relative"}), None) == "relative"
    with pytest.raises(ValueError, match="disagree"):
        _apply_memory_year_labels(_agents({"year_labels": "relative"}, {}), None)


def test_flag_absolute_overrides_a_relative_memory_block():
    agents = _agents({"year_labels": "relative"}, {"year_labels": "relative"})
    assert _apply_memory_year_labels(agents, "absolute") == "absolute"
    assert all(a.memory_config["year_labels"] == "absolute" for a in agents.values())


def test_relative_with_year_refused_for_flood():
    with pytest.raises(ValueError, match="absolute or relative"):
        _apply_memory_year_labels(_agents({"year_labels": "relative_with_year"}), None)


def test_hook_flag():
    assert FinalParityHook(sim=None, runner=None).relative_year_labels is False
    assert FinalParityHook(sim=None, runner=None, relative_year_labels=True).relative_year_labels is True
