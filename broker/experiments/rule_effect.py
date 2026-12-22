"""Split the difference between a run with rules and a run without them. No LLM.

Two runs of one coupled model, one with the rules and one without, differ for two
reasons: the rules stopped some choices, and the agents then chose differently. This
module tells the two apart by running the external model again with recorded choices:

    without     the choices of the run without rules, none of the rules on
    alone[r]    the same choices, rule ``r`` on: a choice that breaks it becomes the
                default action
    all_rules   the same choices, all the rules on
    with_rules  the choices of the run with rules, all the rules on

"The rules" are those that only the first run enforced. A rule that both runs
enforced stays on in every replay and is not part of the split.

``all_rules - without`` is what the rules do when nobody decides differently, and
``with_rules - all_rules`` is the rest: the agents of the two runs chose differently.
``without`` and ``with_rules`` must first return what the two runs logged. A split
from a model that does not reproduce its own logs is refused.

The model is reached through a :class:`ReplayCase`, a small class the case supplies.
``examples/reservoir_control/rule_effect_case.py`` is a complete one.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Protocol, Sequence, Tuple


class NotReproduced(ValueError):
    """Replaying a run's own choices did not return the values the run logged."""


@dataclass(frozen=True)
class RecordedRun:
    """What one finished run recorded."""

    #: What ``start`` needs (seed, options). Must be equal in the two runs.
    setup: Mapping[str, Any]
    #: The rules this run enforced, by the run's own record.
    rules: FrozenSet[str]
    #: Per step: ``(agent, choice carried out)`` in the order they were carried out.
    steps: Sequence[Sequence[Tuple[str, Any]]]
    #: The logged values the replay must return, under the names ``outcomes`` uses.
    outcomes: Mapping[str, Sequence[float]]
    #: Anything else ``breaks`` reads, e.g. each agent's own rating.
    notes: Any = None


class ReplayCase(Protocol):
    """One coupled case, as this module needs it."""

    rules: Tuple[str, ...]            #: every rule id it can replay, in reporting order
    default_choice: Any               #: what a blocked choice becomes
    tolerance: Mapping[str, float]    #: largest accepted error per logged outcome

    def load(self, run_dir: Path) -> RecordedRun: ...

    def start(self, setup: Mapping[str, Any], rules: FrozenSet[str]) -> Any:
        """A new model with only ``rules`` on (for a rule the model itself applies)."""

    def begin_step(self, model: Any, step: int) -> None: ...

    def breaks(self, model: Any, run: RecordedRun, rule: str, step: int, agent: str, choice: Any) -> bool:
        """Whether ``choice`` breaks ``rule`` in the replayed model's present state."""

    def carry_out(self, model: Any, agent: str, choice: Any) -> None: ...

    def end_step(self, model: Any, step: int) -> None: ...

    def outcomes(self, model: Any) -> Mapping[str, Sequence[float]]: ...

    def summary(self, outcomes: Mapping[str, Sequence[float]]) -> Mapping[str, float]:
        """The numbers to split, from one replay's outcomes."""


@dataclass(frozen=True)
class RuleEffect:
    """Each mapping is ``{measure: value}``; see the module docstring."""

    without: Mapping[str, float]
    with_rules: Mapping[str, float]
    alone: Mapping[str, Mapping[str, float]]
    all_rules: Mapping[str, float]
    #: Choices replaced by the default, per rule, in the ``all_rules`` replay. A
    #: choice that breaks several rules counts for the first in the case's order.
    blocked: Mapping[str, int]
    #: Choices the run with rules carried out although they break a rule. Not zero
    #: means the case's ``breaks`` and the run's own checks do not agree, or the run
    #: let a proposal through (``on_retry_exhausted: keep_proposal``).
    carried_out_against: Mapping[str, int]
    #: Largest error of the two reproductions, per logged outcome.
    error: Mapping[str, float]

    def rows(self) -> List[Dict[str, Any]]:
        """One row per measure. ``difference = all_rules + choices``."""
        return [{
            "measure": name,
            "without": value,
            "with_rules": self.with_rules[name],
            "difference": self.with_rules[name] - value,
            **{f"rule:{rule}": self.alone[rule][name] - value for rule in self.alone},
            "all_rules": self.all_rules[name] - value,
            "choices": self.with_rules[name] - self.all_rules[name],
        } for name, value in self.without.items()]


def replay(
    case: ReplayCase, run: RecordedRun, rules: Iterable[str], *, block: bool
) -> Tuple[Mapping[str, Sequence[float]], Counter]:
    """Run the model on ``run``'s choices with ``rules`` on.

    Returns the outcomes and how many choices broke each rule. With ``block`` such a
    choice becomes the default; without it the choice is carried out as recorded.
    """
    active = frozenset(rules)
    broken: Counter = Counter()
    model = case.start(run.setup, active)
    for step, choices in enumerate(run.steps, 1):
        case.begin_step(model, step)
        for agent, choice in choices:
            for rule in case.rules:
                if rule in active and case.breaks(model, run, rule, step, agent, choice):
                    broken[rule] += 1
                    if block:
                        choice = case.default_choice
                        break
            case.carry_out(model, agent, choice)
        case.end_step(model, step)
    return case.outcomes(model), broken


def _errors(case: ReplayCase, replayed: Mapping, run: RecordedRun, label: str) -> Dict[str, float]:
    if set(run.outcomes) != set(case.tolerance):
        raise ValueError("a case needs one tolerance per logged outcome: "
                         f"{sorted(run.outcomes)} vs {sorted(case.tolerance)}")
    errors = {}
    for name, logged in run.outcomes.items():
        values = replayed[name]
        if len(values) != len(logged) or not len(logged):
            raise NotReproduced(f"{label}: {name} has {len(values)} replayed and {len(logged)} logged values")
        errors[name] = max(abs(float(a) - float(b)) for a, b in zip(values, logged))
        # `not <=` and not `>`: a missing value (NaN) must fail too.
        if not all(abs(float(a) - float(b)) <= case.tolerance[name] for a, b in zip(values, logged)):
            raise NotReproduced(
                f"{label}: replaying its own choices does not return its logged {name} "
                f"(largest error {errors[name]:.3g}, accepted {case.tolerance[name]:.3g})"
            )
    return errors


def split_rule_effect(case: ReplayCase, with_rules: RecordedRun, without: RecordedRun) -> RuleEffect:
    """The split for one pair of runs. Raises when the pair cannot be compared."""
    shared, every = without.rules, with_rules.rules
    if not shared < every or not every <= set(case.rules):
        raise ValueError(
            "the first run must enforce every rule of the second and at least one more, all of "
            f"them known to the case ({sorted(case.rules)}); these runs enforced "
            f"{sorted(every)} and {sorted(shared)}"
        )
    added = [rule for rule in case.rules if rule in every - shared]
    if dict(with_rules.setup) != dict(without.setup):
        raise ValueError(f"the runs were not set up alike: {with_rules.setup} vs {without.setup}")
    if [sorted(a for a, _ in s) for s in with_rules.steps] != [sorted(a for a, _ in s) for s in without.steps]:
        raise ValueError("the two runs do not have the same agents in the same steps")

    base, _ = replay(case, without, shared, block=False)
    error = _errors(case, base, without, "the run without rules")
    final, against = replay(case, with_rules, every, block=False)
    for name, value in _errors(case, final, with_rules, "the run with rules").items():
        error[name] = max(error[name], value)
    everything, blocked = replay(case, without, every, block=True)
    return RuleEffect(
        without=case.summary(base),
        with_rules=case.summary(final),
        alone={rule: case.summary(replay(case, without, shared | {rule}, block=True)[0]) for rule in added},
        all_rules=case.summary(everything),
        blocked={rule: blocked[rule] for rule in case.rules if rule in every},
        carried_out_against={rule: against[rule] for rule in case.rules if rule in every},
        error=error,
    )
