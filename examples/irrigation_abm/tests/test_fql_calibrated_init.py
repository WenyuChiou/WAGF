"""
Tests for the FQL calibrated (Hung & Yang 2021) warm-start init.

--fql-init calibrated (2026-09-27 fidelity fix) replaces
FQLState.initialize()'s zero-initialised Q/count/P_Tran tables with
Hung & Yang's own calibrated agent state
(ref/CRSS_DB/CRSS_DB/Initial_Files/All-1109 -- the CLI default since the
2026-09-27 snapshot-choice decision: this is the only Initial_Files
variant whose Q tables are dated the same day, 2020-11-08, as
ALL_colorado_ABM_params_cal_1108.csv; see run_fql_baseline.py's
--fql-init-dir help / create_fql_agents docstring and
docs/irrigation_model_caveats.md item 13 for the other undocumented
variants and the rationale), matching ABM_CRSS_coupling.py's
Q_learning(), which always loads these three files and never
zero-initialises.

Covers:
  (a) synthetic Hung-and-Yang-layout files round-trip into our arrays
      with the documented axis mapping (fql.load_calibrated_tables).
  (b) a missing / NUL-filled / non-finite / wrong-shape file raises
      FQLCalibratedInitError -- no silent zero fallback.
  (c) real data (skipped if ref/ is missing): all 78 agents load from
      Initial_Files/All-1109 with no all-zero Q table, and a 1-year
      --real --no-governance calibrated run no longer shows 73/78
      agents mechanically choosing decrease in year 1.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))

from examples.irrigation_abm.learning.fql import (
    FQLConfig,
    FQLState,
    FQLAgent,
    FQLCalibratedInitError,
    load_calibrated_tables,
    _hy_div_to_state,
)
from examples.irrigation_abm.run_fql_baseline import (
    create_fql_agents,
    run_simulation,
    resolve_prev_action,
)
from examples.irrigation_abm.irrigation_env import (
    IrrigationEnvironment,
    WaterSystemConfig,
)
from examples.irrigation_abm.irrigation_personas import create_profiles_from_data

CRSS_PARAMS_CSV = PROJECT_ROOT / "ref" / "RL-ABM-CRSS" / "ALL_colorado_ABM_params_cal_1108.csv"
CRSS_DB_DIR = PROJECT_ROOT / "ref" / "CRSS_DB" / "CRSS_DB"
FQL_INIT_DIR = CRSS_DB_DIR / "Initial_Files" / "All-1109"  # matches the CLI default
_REAL_REF_AVAILABLE = (
    CRSS_PARAMS_CSV.is_file() and CRSS_DB_DIR.is_dir() and FQL_INIT_DIR.is_dir()
)


def _save_array_like_hy(path: Path, data: np.ndarray, fmt: str) -> None:
    """Reproduce ABM_CRSS_coupling.py's Save_Array on-disk layout: a
    '# Array shape: ...' header, then per-slice whitespace-delimited
    float rows with a '# New slice' comment after every 2D slice (3D
    arrays: one slice per outer index; 4D: one slice per (outer, second)
    index pair). np.loadtxt(comments='#') skips both comment forms, which
    is exactly what load_calibrated_tables relies on.
    """
    shape = data.shape
    with open(path, "w") as f:
        f.write(f"# Array shape: {shape}\n")
        if len(shape) == 3:
            for slice1 in data:
                np.savetxt(f, slice1, fmt=fmt)
                f.write("# New slice\n")
        elif len(shape) == 4:
            for slice1 in data:
                for slice2 in slice1:
                    np.savetxt(f, slice2, fmt=fmt)
                    f.write("# New slice\n")
        else:
            raise ValueError(f"unsupported shape {shape}")


# ── (a) axis mapping round-trip ──

class TestLoadCalibratedTablesAxisMapping:
    """Synthetic Hung & Yang-layout files round-trip with the exact axis
    mapping documented in fql.py / ABM_CRSS_coupling.py: Q_Table ->
    (n_preceding, n_states, n_actions); count/P_Tran ->
    (n_preceding, n_actions, n_states, n_states)."""

    def test_round_trip_axis_mapping(self, tmp_path):
        config = FQLConfig()
        nf, ns, na = config.n_preceding, config.n_states, config.n_actions

        # Distinct per-cell values so a transposed axis is caught.
        q = np.zeros((nf, ns, na))
        for f in range(nf):
            for s in range(ns):
                for a in range(na):
                    q[f, s, a] = f * 1000 + s * 10 + a

        count = np.zeros((nf, na, ns, ns))
        p_tran = np.zeros((nf, na, ns, ns))
        for f in range(nf):
            for a in range(na):
                for s0 in range(ns):
                    for st in range(ns):
                        count[f, a, s0, st] = f * 100000 + a * 10000 + s0 * 100 + st
                        p_tran[f, a, s0, st] = f * 1000 + a * 100 + s0 + st * 0.001

        # Agent name with a space, mirroring real CRSS agent ids
        # (e.g. "Fort Mohave Ind Res AZ") that must round-trip too.
        agent_id = "Test Agent With Space"
        _save_array_like_hy(tmp_path / f"Q_Table_{agent_id}.txt", q, fmt="%10.3f")
        _save_array_like_hy(tmp_path / f"count_{agent_id}.txt", count, fmt="%-10.6f")
        _save_array_like_hy(tmp_path / f"P_Tran_{agent_id}.txt", p_tran, fmt="%-10.6f")

        loaded_q, loaded_count, loaded_p, hashes = load_calibrated_tables(
            agent_id=agent_id, init_dir=tmp_path, config=config,
        )

        assert loaded_q.shape == (nf, ns, na)
        assert loaded_count.shape == (nf, na, ns, ns)
        assert loaded_p.shape == (nf, na, ns, ns)
        np.testing.assert_allclose(loaded_q, q, atol=1e-6)
        np.testing.assert_allclose(loaded_count, count, atol=1e-6)
        np.testing.assert_allclose(loaded_p, p_tran, atol=1e-6)

        for key, fname in [
            ("q_table", f"Q_Table_{agent_id}.txt"),
            ("count", f"count_{agent_id}.txt"),
            ("p_transition", f"P_Tran_{agent_id}.txt"),
        ]:
            expected = hashlib.sha256((tmp_path / fname).read_bytes()).hexdigest()
            assert hashes[key] == expected

    def test_wrong_shape_raises_clear_message(self, tmp_path):
        config = FQLConfig()
        agent_id = "BadShapeAgent"
        bad_q = np.zeros((3, 21, 2))  # wrong n_f -- should be 2
        _save_array_like_hy(tmp_path / f"Q_Table_{agent_id}.txt", bad_q, fmt="%10.3f")
        ok_count = np.ones(
            (config.n_preceding, config.n_actions, config.n_states, config.n_states)
        )
        _save_array_like_hy(tmp_path / f"count_{agent_id}.txt", ok_count, fmt="%-10.6f")
        _save_array_like_hy(tmp_path / f"P_Tran_{agent_id}.txt", ok_count, fmt="%-10.6f")

        with pytest.raises(FQLCalibratedInitError, match="values, expected"):
            load_calibrated_tables(agent_id=agent_id, init_dir=tmp_path, config=config)


# ── (b) no silent zero fallback ──

class TestLoadCalibratedTablesRaisesNoSilentFallback:
    """Missing / NUL-filled / non-finite files raise
    FQLCalibratedInitError; never silently substitute zeros."""

    @staticmethod
    def _write_valid_triplet(tmp_path, agent_id, config):
        nf, ns, na = config.n_preceding, config.n_states, config.n_actions
        q = np.ones((nf, ns, na))
        c = np.ones((nf, na, ns, ns))
        _save_array_like_hy(tmp_path / f"Q_Table_{agent_id}.txt", q, fmt="%10.3f")
        _save_array_like_hy(tmp_path / f"count_{agent_id}.txt", c, fmt="%-10.6f")
        _save_array_like_hy(tmp_path / f"P_Tran_{agent_id}.txt", c, fmt="%-10.6f")

    def test_missing_file_raises(self, tmp_path):
        config = FQLConfig()
        with pytest.raises(FQLCalibratedInitError, match="not found"):
            load_calibrated_tables(agent_id="MissingAgent", init_dir=tmp_path, config=config)

    def test_nul_filled_file_raises(self, tmp_path):
        config = FQLConfig()
        agent_id = "NulAgent"
        self._write_valid_triplet(tmp_path, agent_id, config)
        # Simulate a truncated/crashed write leaving a NUL-filled file.
        (tmp_path / f"Q_Table_{agent_id}.txt").write_bytes(b"\x00" * 64)
        with pytest.raises(FQLCalibratedInitError, match="NUL"):
            load_calibrated_tables(agent_id=agent_id, init_dir=tmp_path, config=config)

    def test_non_finite_file_raises(self, tmp_path):
        config = FQLConfig()
        agent_id = "NonFiniteAgent"
        nf, ns, na = config.n_preceding, config.n_states, config.n_actions
        q = np.ones((nf, ns, na))
        q[0, 0, 0] = np.nan
        c = np.ones((nf, na, ns, ns))
        _save_array_like_hy(tmp_path / f"Q_Table_{agent_id}.txt", q, fmt="%10.3f")
        _save_array_like_hy(tmp_path / f"count_{agent_id}.txt", c, fmt="%-10.6f")
        _save_array_like_hy(tmp_path / f"P_Tran_{agent_id}.txt", c, fmt="%-10.6f")
        with pytest.raises(FQLCalibratedInitError, match="non-finite"):
            load_calibrated_tables(agent_id=agent_id, init_dir=tmp_path, config=config)


# ── P1-a (2026-09-27 review): H&Y-exact state grid ──

class TestHYExactStateGrid:
    """19 of 22 LB agents' real Div_States columns are NOT a 0-to-top
    linspace (e.g. MohaveValleyIDD = [0, 12000, 14000, ..., 50000]), so
    np.linspace(0, grid_top_af, 21) reads the wrong FQL state for them.
    --fql-init calibrated must use the agent's REAL column via
    _hy_div_to_state; --fql-init zero must keep the legacy linspace rule,
    and the two must never mix within one FQLState."""

    def test_synthetic_nonuniform_grid_boundaries(self):
        # A small H&Y-shaped grid: state 0 is a wide catch-all below
        # agt_states[1]=100; states 1-4 are uniform 20-wide bins.
        agt_states = np.array([0.0, 100.0, 120.0, 140.0, 160.0])
        bin_size = agt_states[2] - agt_states[1]  # 20.0
        n_states = len(agt_states)  # 5

        cases = [
            (0.0, 0), (99.9, 0),      # below first bin -> state 0
            (100.0, 1), (119.9, 1),   # [agt_states[1], agt_states[2])
            (120.0, 2), (139.9, 2),
            (140.0, 3), (159.9, 3),
            (160.0, 4),               # top of the real grid -> last state
            (500.0, 4),               # saturates, never out of range
        ]
        for div, expected in cases:
            got = _hy_div_to_state(div, agt_states, bin_size, n_states)
            assert got == expected, f"div={div}: expected state {expected}, got {got}"

    def test_fqlagent_routes_through_state_grid_mode_not_mixed(self):
        agt_states = np.array([0.0, 100.0, 120.0, 140.0, 160.0])
        config = FQLConfig(n_states=5)
        state_hy = FQLState(
            state_bounds=agt_states, state_grid_mode="hy_exact", hy_bin_size=20.0,
        )
        state_hy.initialize(config)
        agent = FQLAgent(config, rng=np.random.default_rng(0))

        # state_bounds[1]-state_bounds[0] would be 100 (WRONG bin size for
        # this grid); hy_bin_size (20) is what must actually get used.
        assert state_hy.bin_size == 100.0
        assert agent._div_to_state(130.0, state_hy) == _hy_div_to_state(130.0, agt_states, 20.0, 5) == 2

        # A "linspace" (legacy, default) FQLState with the SAME
        # state_bounds array must give a DIFFERENT answer for this
        # non-uniform grid, proving the two modes are not accidentally
        # equivalent and cannot be mixed.
        state_legacy = FQLState(state_bounds=agt_states)
        state_legacy.initialize(config)
        assert agent._div_to_state(130.0, state_legacy) != agent._div_to_state(130.0, state_hy)

        # _sample_actions must scale by hy_bin_size (20), not
        # state_bounds[1]-state_bounds[0] (100): same rng draw, exactly a
        # 20/100 = 0.2 ratio between the two modes' magnitudes.
        actions_hy = FQLAgent(config, rng=np.random.default_rng(7))._sample_actions(state_hy)
        actions_legacy = FQLAgent(config, rng=np.random.default_rng(7))._sample_actions(state_legacy)
        np.testing.assert_allclose(actions_hy, actions_legacy * 0.2, atol=1e-9)


@pytest.mark.skipif(
    not _REAL_REF_AVAILABLE,
    reason="CRSS reference data not found under ref/CRSS_DB/CRSS_DB/",
)
class TestHYExactStateGridRealAgents:
    """Pin the two agents the 2026-09-27 review flagged by name: their
    2018 diversion must land at H&Y's own state index under the real
    (non-uniform) grid, not the wrong, higher linspace index (11 and 13
    respectively -- what --fql-init zero's legacy rule would give)."""

    @staticmethod
    def _profiles_by_id():
        profiles = create_profiles_from_data(
            params_csv_path=str(CRSS_PARAMS_CSV), crss_db_dir=str(CRSS_DB_DIR),
            rng=np.random.default_rng(42), paper_water_margin=0.4,
        )
        return {p.agent_id: p for p in profiles}

    def test_mohave_valley_idd_state_9(self):
        p = self._profiles_by_id()["MohaveValleyIDD"]
        state = _hy_div_to_state(p.actual_2018_diversion, p.div_states_grid, p.bin_size_af, 21)
        assert state == 9, f"expected H&Y state 9, got {state} (div={p.actual_2018_diversion})"

    def test_crir_az_state_5(self):
        p = self._profiles_by_id()["CRIR AZ"]
        state = _hy_div_to_state(p.actual_2018_diversion, p.div_states_grid, p.bin_size_af, 21)
        assert state == 5, f"expected H&Y state 5, got {state} (div={p.actual_2018_diversion})"


# ── P1-b (2026-09-27 review): prev_diversion = 2017, zero deviation ──

class TestFirstStepPrevDiversionIs2017:
    """H&Y's first Q-update (yi==0) reads s_0 = state(Div_y0=2017),
    s_t = state(Div_y=2018), and a_t = Div_y - Div_y0 -- giving an exact
    zero reward deviation. prev_diversion must be the 2017 value for
    this to hold; using 2018 (the pre-fix behavior) breaks both the
    deviation and which count-table row gets credited."""

    def test_reward_deviation_is_exactly_zero(self):
        """_compute_reward's deviation term is 0 when prev_action is
        EXACTLY the observed Div_y - Div_y0 change (H&Y's own
        construction), regardless of the regret coefficient."""
        config = FQLConfig(regret=2.5)  # any regret; deviation is 0 either way
        agent = FQLAgent(config, rng=np.random.default_rng(0))
        div_y0 = 100.0   # 2017
        a_t = 20.0       # observed 2017->2018 change
        div_y = div_y0 + a_t  # 2018 = 120.0, by H&Y's own construction
        reward = agent._compute_reward(div_y, div_y0, a_t)
        # deviation = div_y - (div_y0 + a_t) = 0 -> no penalty -> reward = div_y
        assert reward == pytest.approx(div_y)

    def test_count_row_credited_at_2017_state_not_2018(self):
        """The Bayesian posterior update must increment
        count_table[f_t, a_t_idx, state(2017), state(2018)] -- crediting
        the PRIOR (2017) state as the "from" row. Setting
        state.prev_diversion to 2018 (the pre-fix bug) would credit a
        different, wrong cell whenever 2017 and 2018 fall in different
        states, as they deliberately do here."""
        agt_states = np.array([0.0, 100.0, 120.0, 140.0, 160.0])
        config = FQLConfig(n_states=5, forget=False)  # forget=False: no decay noise
        state = FQLState(
            state_bounds=agt_states, state_grid_mode="hy_exact", hy_bin_size=20.0,
        )
        state.initialize(config)
        agent = FQLAgent(config, rng=np.random.default_rng(0))

        div_2017 = 110.0   # state 1: [100, 120)
        div_2018 = 150.0   # state 3: [140, 160) -- deliberately different
        a_t = div_2018 - div_2017
        state.prev_diversion = div_2017   # P1-b fix under test
        state.prev_action = a_t
        f_t = 0
        a_t_idx = int(a_t > 0)  # H&Y's int(a_t > 0); 40 > 0 -> 1

        s_0_expected = _hy_div_to_state(div_2017, agt_states, 20.0, 5)
        s_t_expected = _hy_div_to_state(div_2018, agt_states, 20.0, 5)
        assert (s_0_expected, s_t_expected) == (1, 3)

        before = state.count_table[f_t, a_t_idx, s_0_expected, s_t_expected]
        agent.step(state, current_diversion=div_2018, preceding_factor=(f_t, f_t))
        after = state.count_table[f_t, a_t_idx, s_0_expected, s_t_expected]
        assert after == before + 1, (
            f"expected count_table[{f_t},{a_t_idx},{s_0_expected},{s_t_expected}] "
            f"to increment by 1 (credited to the 2017 state row); "
            f"before={before} after={after}"
        )
        # The WRONG (pre-fix) row -- crediting 2018's own state as s_0 --
        # must NOT have moved.
        wrong_row = state.count_table[f_t, a_t_idx, s_t_expected, :]
        assert np.allclose(wrong_row, 1.0), (
            "count_table row at state(2018) changed -- the update credited "
            "the wrong (2018, not 2017) state as s_0"
        )


@pytest.mark.skipif(
    not _REAL_REF_AVAILABLE,
    reason="CRSS reference data not found under ref/CRSS_DB/CRSS_DB/",
)
class TestCreateFQLAgentsSetsPrevDiversionTo2017:
    """End-to-end: create_fql_agents(fql_init='calibrated') itself must
    set FQLState.prev_diversion to the OBSERVED 2017 value, not 2018 --
    the actual site of the pre-fix bug (step()'s own math was already
    correct; it was the caller that fed it the wrong prev_diversion)."""

    def test_mohave_valley_idd_prev_diversion_is_2017(self):
        profiles = create_profiles_from_data(
            params_csv_path=str(CRSS_PARAMS_CSV), crss_db_dir=str(CRSS_DB_DIR),
            rng=np.random.default_rng(42), paper_water_margin=0.4,
        )
        p = {pr.agent_id: pr for pr in profiles}["MohaveValleyIDD"]
        assert p.actual_2017_diversion != p.actual_2018_diversion  # not a tie agent

        agents = create_fql_agents(
            profiles, seed=42, fql_init="calibrated",
            fql_init_dir=FQL_INIT_DIR, crss_db_dir=CRSS_DB_DIR,
        )
        _, state = agents["MohaveValleyIDD"]
        assert state.prev_diversion == pytest.approx(p.actual_2017_diversion)
        assert state.prev_diversion != pytest.approx(p.actual_2018_diversion)
        assert state.init_provenance["prev_diversion_2017"] == pytest.approx(p.actual_2017_diversion)


class TestResolvePrevActionNoSilentFallback:
    """(v)/2026-09-27 review: resolve_prev_action must never silently
    default prev_action/prev_diversion to 0.0; it raises when neither
    Hung & Yang's own QL_Div files nor the historical annual series have
    data for this agent."""

    def test_raises_when_no_source_available(self):
        from examples.irrigation_abm.irrigation_personas import IrrigationAgentProfile
        profile = IrrigationAgentProfile(
            agent_id="NoHistoryAgent", basin="lower_basin", cluster="aggressive",
            actual_2017_diversion=None, actual_2018_diversion=None,
        )
        with pytest.raises(FQLCalibratedInitError, match="could not resolve"):
            resolve_prev_action(profile, crss_db_dir=None)

    @pytest.mark.skipif(not _REAL_REF_AVAILABLE, reason="CRSS reference data not found")
    def test_real_agents_never_fall_back_to_zero(self):
        """WP5 review (2026-09-30, item 5): the Upper Basin follows H&Y's
        own yi==0 override (ABM_CRSS_coupling.py lines 642-643) -- Div_y0
        is the 2018 value there, not 2017 -- so resolve_prev_action's
        second return value is basin-dependent, not uniformly the 2017
        value."""
        profiles = create_profiles_from_data(
            params_csv_path=str(CRSS_PARAMS_CSV), crss_db_dir=str(CRSS_DB_DIR),
            rng=np.random.default_rng(42), paper_water_margin=0.4,
        )
        for p in profiles:
            prev_action, prev_div_2017, source = resolve_prev_action(p, CRSS_DB_DIR)
            assert source in {"ql_div_csv", "historical_annual_series"}
            if p.basin == "upper_basin":
                assert prev_action == pytest.approx(0.0)
                assert prev_div_2017 == pytest.approx(p.actual_2018_diversion)
            else:
                assert prev_div_2017 == pytest.approx(p.actual_2017_diversion)


# ── (c) real data ──

@pytest.mark.skipif(
    not _REAL_REF_AVAILABLE,
    reason=(
        "CRSS reference data not found under ref/CRSS_DB/CRSS_DB/ "
        "(see run_fql_baseline.py --real / --fql-init-dir default)"
    ),
)
class TestCalibratedInitRealData:
    """All 78 real CRSS agents load from Initial_Files/All-1109 with no
    all-zero Q table, and a 1-year --real --no-governance calibrated run
    no longer shows 73/78 agents mechanically choosing decrease in year
    1 -- the fidelity defect this fix addresses."""

    @staticmethod
    def _build_real_profiles(seed=42):
        return create_profiles_from_data(
            params_csv_path=str(CRSS_PARAMS_CSV),
            crss_db_dir=str(CRSS_DB_DIR),
            rng=np.random.default_rng(seed),
            paper_water_margin=0.4,
        )

    def test_all_78_agents_load_calibrated_no_all_zero_q(self):
        profiles = self._build_real_profiles()
        assert len(profiles) == 78, f"expected 78 real CRSS agents, got {len(profiles)}"

        agents = create_fql_agents(
            profiles, seed=42, fql_init="calibrated",
            fql_init_dir=FQL_INIT_DIR, crss_db_dir=CRSS_DB_DIR,
        )
        assert len(agents) == 78
        for aid, (_, state) in agents.items():
            assert state.q_table is not None
            assert not np.allclose(state.q_table, 0), (
                f"{aid}: calibrated Q_Table loaded as all-zero -- expected "
                "Hung & Yang's own trained end-of-2018 state"
            )
            assert state.init_provenance.get("fql_init") == "calibrated"
            assert state.init_provenance.get("q_table_sha256")
            assert state.init_provenance.get("prev_action_source") in {
                "ql_div_csv", "historical_annual_series",
            }
            assert state.init_provenance.get("state_grid_mode") == "hy_exact"

    def test_one_year_real_nogovernance_decrease_split_not_73_of_78(self, tmp_path):
        seed = 42
        np.random.seed(seed)
        profiles = self._build_real_profiles(seed=seed)

        config = WaterSystemConfig(seed=seed)
        env = IrrigationEnvironment(config)
        env.initialize_from_profiles(profiles)

        precip_csv = CRSS_DB_DIR / "HistoricalData" / "PrismWinterPrecip_ST_NOAA_Future.csv"
        if precip_csv.exists():
            env.load_crss_precipitation(str(precip_csv))

        fql_agents = create_fql_agents(
            profiles, seed=seed, fql_init="calibrated",
            fql_init_dir=FQL_INIT_DIR, crss_db_dir=CRSS_DB_DIR,
        )
        profiles_dict = {p.agent_id: p for p in profiles}

        logs = run_simulation(
            env=env, fql_agents=fql_agents, profiles=profiles_dict,
            n_years=1, output_dir=tmp_path, seed=seed, no_governance=True,
        )
        year1 = [row for row in logs if row["year"] == 1]
        assert len(year1) == 78

        n_increase = sum(1 for r in year1 if r["yearly_decision"] == "increase_demand")
        n_decrease = sum(1 for r in year1 if r["yearly_decision"] == "decrease_demand")
        n_maintain = sum(1 for r in year1 if r["yearly_decision"] == "maintain_demand")
        print(
            f"[calibrated init] year-1 split: increase={n_increase} "
            f"decrease={n_decrease} maintain={n_maintain} / {len(year1)}"
        )
        assert n_decrease != 73, (
            f"calibrated init still mechanically decreases 73/78 agents in "
            f"year 1 (increase={n_increase} decrease={n_decrease} "
            f"maintain={n_maintain}) -- the fidelity fix did not change "
            "behavior"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
