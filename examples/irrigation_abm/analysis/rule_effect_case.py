"""The irrigation case for ``broker.tools.rule_effect_split`` (78 real agents).

Covers the rules that the ``strict`` and ``disabled`` arms differ in:

* ``high_scarcity_no_increase``: no increase when the agent rated scarcity H or VH.
  The rating is the one the agent first gave in the run being replayed.
* ``low_scarcity_no_decrease``: no decrease when it rated scarcity VL or L.
* ``supply_gap_block_increase``: no increase in a year when the agent's supply is
  short. The supply ratio is the one the run recorded.
* ``beneficial_use_limit``: no increase at the use limit, in the state of the replayed
  model; with the rule on, the model also trims an increase that would pass the limit.

A choice is the skill that was carried out; how large a step it is comes from the
model's own (seed, year, agent, skill) draw, as in the run.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, FrozenSet, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from broker.experiments.rule_effect import RecordedRun
from broker.governance.rule_modes import enforced_rule_ids
from examples.irrigation_abm.irrigation_env import IrrigationEnvironment, WaterSystemConfig
from examples.irrigation_abm.irrigation_personas import create_profiles_from_data

AGENT_TYPE = "irrigation_farmer"
#: What each rule blocks, and the notes entry it reads (None: the model's state).
RULES = {
    "high_scarcity_no_increase": ("increase_demand", "rated_high"),
    "low_scarcity_no_decrease": ("decrease_demand", "rated_low"),
    "supply_gap_block_increase": ("increase_demand", "short_supply"),
    "beneficial_use_limit": ("increase_demand", None),
}
#: In both arms, and applied by the water model itself.
SHARED_RULES = {"water_right_cap", "minimum_utilisation_floor"}
STORAGE = ("mead_storage_maf", "mead_storage_end_maf", "powell_storage_maf", "powell_storage_end_maf")


class IrrigationCase:
    rules = tuple(RULES)
    default_choice = "maintain_demand"
    tolerance = {**{name: 1e-9 for name in STORAGE}, "lake_mead_level": 1e-6,
                 "upper_basin_request_af": 1e-3, "lower_basin_request_af": 1e-3}

    def __init__(self, ref_dir: Optional[Path] = None) -> None:
        #: Folder with the CRSS reference data (``ref/`` in the repository root).
        self.ref_dir = Path(ref_dir or Path(__file__).resolve().parents[3] / "ref")

    def load(self, run_dir: Path) -> RecordedRun:
        manifest = json.loads((run_dir / "reproducibility_manifest.json").read_text(encoding="utf-8"))
        log = pd.read_csv(run_dir / "simulation_log.csv", low_memory=False).sort_values("year", kind="stable")
        audit = pd.read_csv(run_dir / f"{AGENT_TYPE}_governance_audit.csv",
                            encoding="utf-8-sig", low_memory=False)
        active = set(enforced_rule_ids(manifest, AGENT_TYPE) - SHARED_RULES)
        if "irrigation_governance_validator" in manifest["custom_validators_resolved"]:
            active.add("supply_gap_block_increase")
        if active - set(self.rules):
            raise ValueError(f"{run_dir} ran with rules this case does not replay: {sorted(active - set(self.rules))}")

        key = list(zip(audit.agent_id, audit.year))
        rating = audit.initial_labels.map(lambda s: (re.search(r"WSA_LABEL=(\w+)", str(s)) or [None, None])[1])
        years = [year for _, year in log.groupby("year", sort=True)]
        upper = log.basin == "upper_basin"
        return RecordedRun(
            setup={"seed": manifest["seed"], "paper_water_margin": manifest["paper_water_margin"],
                   "cluster_method": manifest["cluster_method"],
                   "beneficial_use_margin": manifest["beneficial_use_limit"]["beneficial_use_margin"]},
            rules=frozenset(active),
            steps=[list(zip(year.agent_id, year.executed_decision)) for year in years],
            outcomes={
                **{name: [year[name].iloc[0] for year in years] for name in (*STORAGE, "lake_mead_level")},
                "upper_basin_request_af": log.request[upper].tolist(),
                "lower_basin_request_af": log.request[~upper].tolist(),
            },
            notes={"rated_high": {k for k, r in zip(key, rating) if r in ("H", "VH")},
                   "rated_low": {k for k, r in zip(key, rating) if r in ("VL", "L")},
                   "short_supply": {k for k, short in zip(
                       key, audit.state_supply_physical_ratio < audit.state_full_supply_ratio) if short}},
        )

    def start(self, setup: Mapping[str, Any], rules: FrozenSet[str]) -> Any:
        crss = self.ref_dir / "CRSS_DB" / "CRSS_DB"
        profiles = create_profiles_from_data(
            params_csv_path=str(self.ref_dir / "RL-ABM-CRSS" / "ALL_colorado_ABM_params_cal_1108.csv"),
            crss_db_dir=str(crss), rng=np.random.default_rng(setup["seed"]),
            paper_water_margin=setup["paper_water_margin"], cluster_method=setup["cluster_method"])
        env = IrrigationEnvironment(WaterSystemConfig(seed=setup["seed"]))
        env.initialize_from_profiles(profiles)
        env.configure_beneficial_use_limit(profiles, enabled="beneficial_use_limit" in rules,
                                           margin=setup["beneficial_use_margin"], require_peak=True)
        env.load_crss_precipitation(str(crss / "HistoricalData" / "PrismWinterPrecip_ST_NOAA_Future.csv"))
        return SimpleNamespace(env=env, order=[], series={name: [] for name in self.tolerance})

    def begin_step(self, model: Any, step: int) -> None:
        env = model.env
        env.advance_year()
        model.order = []
        model.series["mead_storage_maf"].append(env._mead_storage[-1])
        model.series["powell_storage_maf"].append(env._powell_storage)
        model.series["lake_mead_level"].append(env._mead_history[-1])

    def breaks(self, model: Any, run: RecordedRun, rule: str, step: int, agent: str, choice: Any) -> bool:
        blocked_skill, note = RULES[rule]
        if choice != blocked_skill:
            return False
        if note is None:
            return bool(model.env._agents[agent]["at_beneficial_use_limit"])
        return (agent, step) in run.notes[note]

    def carry_out(self, model: Any, agent: str, choice: Any) -> None:
        done = model.env.execute_skill(SimpleNamespace(agent_id=agent, skill_name=choice, parameters={}))
        if not done.success:
            raise ValueError(f"the water model refused {choice!r} for {agent}: {done.error}")
        model.order.append(agent)

    def end_step(self, model: Any, step: int) -> None:
        settled = model.env.settle_year()
        for name in ("mead_storage_end_maf", "powell_storage_end_maf"):
            model.series[name].append(float(settled[name]))
        for agent in model.order:
            state = model.env._agents[agent]
            model.series["upper_basin_request_af" if state["basin"] == "upper_basin"
                         else "lower_basin_request_af"].append(state["request"])

    def outcomes(self, model: Any) -> Mapping[str, Sequence[float]]:
        return model.series

    def summary(self, outcomes: Mapping[str, Sequence[float]]) -> Mapping[str, float]:
        return {
            "Upper Basin request over all years (MAF)": sum(outcomes["upper_basin_request_af"]) / 1e6,
            "Lower Basin request over all years (MAF)": sum(outcomes["lower_basin_request_af"]) / 1e6,
            "Lake Powell mean end-of-year storage (MAF)": float(np.mean(outcomes["powell_storage_end_maf"])),
            "Lake Mead mean level (ft)": float(np.mean(outcomes["lake_mead_level"])),
        }
