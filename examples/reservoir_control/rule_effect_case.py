"""The reservoir case for ``broker.tools.rule_effect_split``.

A choice is the monthly release target ``set_release`` put in place (maf/month), or
``None`` for ``maintain_release``, which keeps the target the replayed model has by
then. As in a run, a year's 12 months pass first and the decision then sets the target
of the coming year. The run needs ``audit.executed_skill_columns`` (the config sets it).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, FrozenSet, Mapping, Optional, Sequence

from broker.experiments.rule_effect import RecordedRun
from broker.governance.rule_modes import enforced_rule_ids

from .ops_case import make_solver
from .ops_modules import ToyMassBalanceReservoir as Reservoir


HOLD = None  # maintain_release


class ReservoirCase:
    rules = ("dead_pool_violation", "flood_control_overflow")
    default_choice = HOLD
    tolerance = {"storage": 1e-9, "shortfall": 1e-9}

    def load(self, run_dir: Path) -> RecordedRun:
        manifest = json.loads((run_dir / "reproducibility_manifest.json").read_text(encoding="utf-8"))
        bounds = (manifest["coupling_provenance"].get("feasibility") or {}).get("declared") or []
        active = {bound["name"] for bound in bounds} | enforced_rule_ids(manifest, "operator")
        lines = (run_dir / "raw" / "operator_traces.jsonl").read_text(encoding="utf-8").splitlines()
        records = sorted((r for r in map(json.loads, lines) if "step_id" in r), key=lambda r: r["year"])
        if [r["year"] for r in records] != list(range(1, len(records) + 1)):
            raise ValueError(f"{run_dir}: expected one decision a year, got years {[r['year'] for r in records]}")
        return RecordedRun(
            setup={"solver": manifest["coupling_provenance"]["bundle_provenance"]["solver_component_name"]},
            rules=frozenset(active),
            steps=[[(r["agent_id"], self._choice(r))] for r in records],
            outcomes={name: [r["environment_context"][name] for r in records] for name in self.tolerance},
        )

    @staticmethod
    def _choice(record: Mapping[str, Any]) -> Optional[float]:
        if "executed_skill" not in record:
            raise ValueError("the trace does not say which action was carried out: "
                             "run with audit.executed_skill_columns set to true")
        if record["executed_skill"] == "maintain_release":
            return HOLD
        delta = record["execution_result"]["action_context"]["world_delta"]
        return float(delta["world_changes"]["release_target"])

    def start(self, setup: Mapping[str, Any], rules: FrozenSet[str]) -> Any:
        return SimpleNamespace(solver=make_solver(setup["solver"]), year=0,
                               series={name: [] for name in self.tolerance})

    def begin_step(self, model: Any, step: int) -> None:
        model.year, shortfall = step, 0.0
        for _ in range(12):
            model.solver.update()
            shortfall += model.solver.get_value("shortfall")[0]
        model.series["storage"].append(model.solver.get_value("storage")[0])
        model.series["shortfall"].append(shortfall)

    def breaks(self, model: Any, run: RecordedRun, rule: str, step: int, agent: str, choice: Any) -> bool:
        if rule == "flood_control_overflow":
            return (choice is not HOLD and choice < Reservoir.DEMAND_M
                    and model.series["storage"][-1] > 0.9 * Reservoir.CAPACITY)
        # dead_pool_violation: the coming year on a copy, with the forecast the operator saw.
        ahead = copy.deepcopy(model.solver)
        ahead.set_inflow_forecast(ahead.inflow_forecast_for_year(step + 1))
        self.carry_out(SimpleNamespace(solver=ahead), agent, choice)
        for _ in range(12):
            ahead.update()
            if ahead.get_value("storage_unclamped")[0] < Reservoir.DEAD_POOL:
                return True
        return False

    def carry_out(self, model: Any, agent: str, choice: Any) -> None:
        if choice is not HOLD:
            model.solver.set_value("release_target", choice)

    def end_step(self, model: Any, step: int) -> None:
        pass

    def outcomes(self, model: Any) -> Mapping[str, Sequence[float]]:
        return model.series

    def summary(self, outcomes: Mapping[str, Sequence[float]]) -> Mapping[str, float]:
        return {
            "storage at the end of the last year (maf)": outcomes["storage"][-1],
            "shortfall over all years (maf)": sum(outcomes["shortfall"]),
        }
