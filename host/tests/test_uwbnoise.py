"""Notebook toolkit (notebooks/uwbnoise): statistical tests must be calibrated, not just run."""

from __future__ import annotations

import json

import numpy as np
import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("matplotlib")

from uwbnoise import data, design, effects, phase, physics  # noqa: E402
from uwbnoise import models as nm  # noqa: E402
from uwbnoise import stats as ns  # noqa: E402


def ar1_runs(n_runs: int, n: int, phi: float, sigma: float, run_sd: float, seed: int, shift: float = 0.0):
    """Runs with an AR(1) within-run process plus an independent per-run offset (the cluster effect)."""
    rng = np.random.default_rng(seed)
    runs = []
    for _ in range(n_runs):
        e = rng.standard_normal(n) * sigma * np.sqrt(1 - phi**2)
        x = np.empty(n)
        x[0] = rng.standard_normal() * sigma
        for i in range(1, n):
            x[i] = phi * x[i - 1] + e[i]
        runs.append(x + shift + rng.standard_normal() * run_sd)
    return runs


def test_tags_and_legacy_labels():
    assert data.parse_tags("E4 d=1.5 tx_yaw=90 obst=wood mount=3, note") == {
        "true_distance_m": 1.5, "tx_yaw_deg": 90.0, "obstacle": "wood", "mount": 3.0,
    }  # fmt: skip
    assert data.legacy_labels("base 1.25 tx + 180d rx + 90d confirmation") == {
        "tx_yaw_deg": 180.0,
        "rx_yaw_deg": 90.0,
    }
    assert data.legacy_labels("table 6 planche plastique et bois")["obstacle"] == "plastic+wood"


def test_effective_sample_size_tracks_autocorrelation():
    (x,) = ar1_runs(1, 20000, 0.8, 1.0, 0.0, seed=1)
    # theory: tau = (1+phi)/(1-phi) = 9
    assert 20000 / 9 * 0.7 < ns.effective_sample_size(x) < 20000 / 9 * 1.4
    white = np.random.default_rng(2).standard_normal(5000)
    assert ns.effective_sample_size(white) > 0.8 * 5000
    assert ns.ljung_box(x)[1] < 1e-6 < 0.01 < ns.ljung_box(white)[1]


def test_adjust_pvalues():
    p = [0.01, 0.04, 0.03]
    assert np.allclose(ns.adjust_pvalues(p, "holm"), [0.03, 0.06, 0.06])
    assert np.allclose(ns.adjust_pvalues(p, "bh"), [0.03, 0.04, 0.04])


def test_cluster_permutation_is_calibrated_under_null_and_detects_shift():
    p_null = []
    for seed in range(30):
        a = ar1_runs(10, 300, 0.5, 0.01, 0.003, seed=100 + seed)
        b = ar1_runs(10, 300, 0.5, 0.01, 0.003, seed=200 + seed)
        p_null.append(ns.cluster_permutation_test(a, b, n_perm=500, shape=False, seed=seed)["p_mean_diff"])
    assert np.mean(np.array(p_null) < 0.05) < 0.2  # nominal 5%, allow Monte-Carlo slack

    a = ar1_runs(10, 300, 0.5, 0.01, 0.003, seed=1)
    b = ar1_runs(10, 300, 0.5, 0.01, 0.003, seed=2, shift=0.02)
    r = ns.compare_datasets(a, b, n_perm=1000, n_boot=1000)
    assert r["p_mean_diff"] < 0.01 and r["welch_p_mean"] < 0.01
    lo, hi = r["mean_diff_lo"], r["mean_diff_hi"]
    assert lo < 0.02 < hi


def test_cluster_test_is_stricter_than_naive_pooling_with_run_offsets():
    # Large run-to-run offsets and no real effect: pooling all samples would claim significance.
    a = ar1_runs(8, 500, 0.3, 0.005, 0.01, seed=7)
    b = ar1_runs(8, 500, 0.3, 0.005, 0.01, seed=8)
    pooled_p = ns.stats.ttest_ind(np.concatenate(b), np.concatenate(a), equal_var=False).pvalue
    cluster_p = ns.cluster_permutation_test(a, b, n_perm=2000, shape=False)["p_mean_diff"]
    assert cluster_p > pooled_p


def test_scale_and_shape_effects():
    rng = np.random.default_rng(0)
    a = [rng.normal(0, 0.01, 400) for _ in range(10)]
    b = [rng.normal(0, 0.02, 400) for _ in range(10)]
    r = ns.cluster_permutation_test(a, b, n_perm=500)
    assert r["p_log_std_ratio"] < 0.01 and abs(r["log_std_ratio"] - np.log(2)) < 0.1
    heavy = [rng.standard_t(3, 400) * 0.01 for _ in range(10)]
    same_scale = [rng.normal(0, 0.01, 400) for _ in range(10)]
    assert ns.cluster_permutation_test(same_scale, heavy, n_perm=300)["p_shape_ks"] < 0.05


def test_variance_components_recovers_batch_effect():
    rng = np.random.default_rng(3)
    batches = {}
    for i in range(6):
        offset = rng.normal(0, 0.01)
        batches[f"b{i}"] = [offset + rng.normal(0, 0.003) + rng.normal(0, 0.01, 300) for _ in range(10)]
    vc = ns.variance_components(batches)
    assert 0.005 < vc["sd_between_batch_m"] < 0.02
    assert vc["within_run"] == pytest.approx(0.01**2, rel=0.2)


def test_minimum_detectable_difference_roundtrip():
    delta = ns.minimum_detectable_difference(0.01, 10, 10)
    assert ns.units_needed(delta, 0.01) in (10, 11)


def test_family_comparison_prefers_heavy_tails_for_student_t_data():
    x = np.random.default_rng(0).standard_t(3, 6000) * 0.01
    table = ns.compare_families(x)
    assert table.loc[0, "family"] in {"student_t", "laplace", "gmm2"}
    assert table.set_index("family").loc["normal", "d_aic"] > 50


def test_fit_family_accepts_manual_gmm_component_count():
    rng = np.random.default_rng(0)
    x = np.concatenate([rng.normal(-2, 0.3, 300), rng.normal(2, 0.3, 300)])

    fitted = ns.fit_family("gmm:3", x)

    assert fitted.gm.n_components == 3


def test_fit_family_selects_gmm_component_count_by_bic():
    rng = np.random.default_rng(0)
    x = np.concatenate([rng.normal(-2, 0.3, 300), rng.normal(2, 0.3, 300)])

    fitted = ns.fit_family("gmm:auto", x, gmm_max_components=4)

    assert fitted.gm.n_components == 2


def test_fit_family_log_normal_alias_fits_centered_errors():
    x = np.random.default_rng(0).lognormal(0, 0.4, 500)
    x -= np.median(x)

    fitted = ns.fit_family("lognormal", x)

    assert np.isfinite(fitted.logpdf(x)).all()


def synthetic_samples() -> pd.DataFrame:
    rng = np.random.default_rng(0)
    rows = []
    for b, (d, rot) in enumerate(
        [(0.3, 0), (0.5, 0), (0.8, 0), (1.2, 0), (0.3, 90), (0.8, 90), (1.2, 90)] * 2
    ):
        n = 400
        err = 0.05 * (rot == 90) + 0.01 * d + rng.standard_t(5, n) * 0.005 * (1 + d)
        rows.append(pd.DataFrame({"batch_id": f"b{b}", "distance_m": d, "rot": str(rot), "err_m": err}))
    return pd.concat(rows, ignore_index=True)


def test_scoreboard_rewards_models_that_know_the_conditions():
    samples = synthetic_samples()
    summary, per_batch = nm.scoreboard(
        {
            "global": lambda: nm.LookupModel(),
            "parametric": lambda: nm.ParametricModel(categorical=["rot"], numeric=["distance_m"]),
        },
        samples,
        group="batch_id",
    )
    assert summary.index[0] == "parametric"
    assert summary.loc["parametric", "mean_ll"] > summary.loc["global", "mean_ll"] + 0.5
    assert 0.8 < summary.loc["parametric", "cover90"] < 0.97
    assert set(per_batch["model"]) == {"global", "parametric"}


def test_simulated_runs_keep_marginal_and_autocorrelation():
    samples = synthetic_samples()
    model = nm.ParametricModel(categorical=["rot"]).fit(samples)
    runs = nm.simulate_runs(model, {"distance_m": 0.8, "rot": "90"}, n_runs=4, n_samples=3000, phi=0.6)
    loc, scale = model.predict(pd.DataFrame([{"distance_m": 0.8, "rot": "90", "err_m": 0}]))  # tau == 0 here
    pooled = np.concatenate(runs)
    assert pooled.mean() == pytest.approx(loc[0], abs=0.002)
    assert pooled.std() == pytest.approx(scale[0] * model.law.std(), rel=0.15)
    assert nm.estimate_phi(runs) == pytest.approx(0.6, abs=0.1)


def test_batch_effect_splits_between_and_within_batch_spread():
    rng = np.random.default_rng(5)
    frames = []
    for b in range(
        12
    ):  # same condition, each batch has an unexplained offset (sd 20 mm), within-batch sd 5 mm
        offset = rng.normal(0, 0.02)
        frames.append(
            pd.DataFrame(
                {"batch_id": f"b{b}", "distance_m": 0.5, "err_m": offset + rng.normal(0, 0.005, 500)}
            )
        )
    samples = pd.concat(frames, ignore_index=True)
    model = nm.LookupModel(heavy_tail=False, batch_col="batch_id").fit(samples)
    loc, scale = model.predict(samples.iloc[:1])
    _, within = model._predict(samples.iloc[:1])
    assert model.tau == pytest.approx(0.02, rel=0.5)
    assert within[0] == pytest.approx(0.005, rel=0.1)
    assert scale[0] == pytest.approx(np.hypot(model.tau, 0.005), rel=0.01)
    batch_means = [
        np.concatenate(nm.simulate_runs(model, {"distance_m": 0.5}, 5, 50, seed=k, batch_effect=True)).mean()
        for k in range(30)
    ]
    assert np.std(batch_means) == pytest.approx(
        model.tau, rel=0.5
    )  # each simulated batch gets its own offset


# ------------------------------------------------------------------------------- data loading


def _write_batch(root, batch_id: str, name: str, notes: str = "", distance: float = 1.0, n: int = 120):
    """A tiny recorded batch: one completed run whose second half is the reverse direction."""
    folder = root / batch_id
    run_dir = folder / "runs" / "r1"
    run_dir.mkdir(parents=True)
    state = {
        "period_ms": 25,
        "channel": 9,
        "preamble": 512,
        "data_rate": 6800,
        "tx_power": 0x85858585,
        "jitter_ms": 3,
    }
    manifest = {
        "batch_id": batch_id,
        "config": {"name": name, "notes": notes, "duration_s": 3.0, "run_count": 1, "swaps_per_run": 1},
        "prior": {"expected_distance_m": distance, "uncertainty_m": 0.001},
        "radio": {"boards": {"tx": {"state": {"board": 1, **state, "tx_ant_dly": 16369}},
                             "rx": {"state": {"board": 2, **state, "tx_ant_dly": 16407}}}},
        "started_at": "2026-12-01T10:00:00+00:00",
        "outcome": "completed",
        "runs": [{"run_id": "run-0001", "state": "completed", "session": "runs/r1", "direction": "forward",
                  "started_at": "2026-12-01T10:00:00+00:00", "duration_s": 3.0, "sample_yield_pct": 99.0,
                  "health_delta": {"sequence_gaps": 0}}],
    }  # fmt: skip
    (folder / "manifest.json").write_text(json.dumps(manifest))
    lines = []
    ra, da = 83_190_000, 83_189_700
    for i in range(n):
        fwd = i < n // 2
        rb, db = 186_640_000 + i, 186_639_000
        raw = round(float(physics.range_m(ra, rb, da, db)), 4)
        lines.append(json.dumps({
            "type": "range", "v": 2, "board": 1 if fwd else 2, "peer": 2 if fwd else 1, "seq": i,
            "time_ms": (1000 if fwd else 900_000) + 25 * i,
            "host_time": f"2026-12-01T10:00:{i * 0.025:06.3f}+00:00",
            "raw_m": raw, "corrected_m": raw, "valid": True, "direction": "forward" if fwd else "reverse",
            "ipatov_fp_index": 47_300 + (i * 7) % 64, "ra_dtu": ra, "rb_dtu": rb, "da_dtu": da, "db_dtu": db,
            "ipatov_power": 450, "ipatov_f1": 21000, "ipatov_f2": 27000, "ipatov_f3": 25000,
            "ipatov_accum_count": 115,
        }))  # fmt: skip
    (run_dir / "telemetry.ndjson").write_text("\n".join(lines) + "\nnot json\n")


def test_loader_resolves_labels_segments_and_derived_columns(tmp_path):
    exp = tmp_path / "experiments"
    _write_batch(exp, "aaaa1111", "E4 sweep", notes="d=1.5 tx_yaw=90 mount=2")
    _write_batch(exp, "bbbb2222", "plain batch")
    (exp / "archives" / "cccc3333").mkdir(parents=True)  # archived batches are never read
    csv = tmp_path / "conditions.csv"

    b = data.load_batches(exp, csv)
    assert list(b.batch_id) == ["aaaa1111", "bbbb2222"]
    first = b.set_index("batch_id").loc["aaaa1111"]
    assert (
        first.distance_m == 1.5 and first.tx_yaw_deg == 90 and first["mount"] == 2 and first.tx_power_db == -6
    )
    assert first.rig == "rig2" and first.swap_mode == "in-run x1"
    assert csv.exists()

    # the CSV wins over tags and is never overwritten by a later load
    edited = pd.read_csv(csv)
    edited.loc[edited.batch_id == "bbbb2222", "obstacle"] = "wood"
    edited.to_csv(csv, index=False)
    b = data.load_batches(exp, csv)
    assert b.set_index("batch_id").loc["bbbb2222", "obstacle"] == "wood"

    ds = data.load(experiments=exp, conditions_csv=csv)
    s = ds.samples
    assert len(s) == 240 and s["unit"].nunique() == 4  # 2 batches × 2 direction segments
    assert set(s.loc[s.direction == "reverse", "segment"]) == {1}
    assert s["t_s"].max() < 3.1  # host time, not the other board's device clock
    assert np.allclose(s["range_full_m"], s["raw_m"], atol=5.1e-5)
    assert np.allclose(
        s.loc[s.batch_id == "aaaa1111", "err_m"], s.loc[s.batch_id == "aaaa1111", "raw_m"] - 1.5
    )
    assert "mount" in s and s["fp_phase"].between(0, 1).all()
    q = data.run_quality(ds, min_samples=100)
    assert q["ok"].all() and (q["missing"] == 0).all()


# ------------------------------------------------------------------------------------ physics


def test_dstwr_physics():
    ra, rb, da, db = 83_190_000.0, 186_640_000.0, 83_189_000.0, 186_639_000.0
    w = physics.rx_timestamp_weights(ra, rb, da, db)
    assert sum(float(v) for v in w.values()) == pytest.approx(1.0)
    assert float(w["w_answer_rx"]) == pytest.approx(0.5, abs=0.01)
    # initiator clock 2 ppm fast: both of its intervals read 2 ppm longer
    k = 1 + 2e-6
    assert float(physics.clock_offset_ppm(ra * k, rb, da, db * k)) == pytest.approx(2.0, abs=0.05)
    assert float(physics.fp_phase(47_360 + 16)) == 0.25 and float(physics.fp_tap(47_360 + 16)) == 740


# ------------------------------------------------------------------------- phase model / samplers


def _phase_samples(seed: int = 0, n: int = 3000) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    frames = []
    for b in range(4):
        ph = rng.random(n)
        err = 0.015 * np.cos(2 * np.pi * ph) + 0.01 * np.sin(4 * np.pi * ph) + rng.normal(0, 0.01, n)
        frames.append(
            pd.DataFrame({"batch": f"b{b}", "unit": f"b{b}/u", "fp_phase": ph, "err_m": err, "init": "b1"})
        )
    return pd.concat(frames, ignore_index=True)


def test_harmonic_model_recovers_curve_and_cross_fits():
    s = _phase_samples()
    m = nm.ParametricModel(numeric=[], harmonics={"fp_phase": 2}, harmonics_by="init", heavy_tail=False).fit(
        s
    )
    truth = 0.015 * np.cos(2 * np.pi * s.fp_phase) + 0.01 * np.sin(4 * np.pi * s.fp_phase)
    assert np.std(m.harmonic_part(s) - truth) < 1e-3
    nm.add_phase_corrected(s, k=2, by=["init"])
    assert s["err_pc_m"].std() == pytest.approx(0.01, rel=0.1)
    assert json.dumps(m.to_dict())  # exportable


def test_diagnostic_clipping_keeps_scale_finite():
    s = _phase_samples().assign(gap=lambda d: np.random.default_rng(1).normal(-4.5, 0.2, len(d)))
    m = nm.ParametricModel(numeric=[], diag=["gap"], diag_in_scale=True, heavy_tail=False).fit(s)
    _, scale = m.predict(pd.DataFrame({"gap": [-4.5, -60.0], "err_m": 0.0}))
    assert scale[1] < 10 * scale[0]


def test_phase_walk_reproduces_regular_steps():
    inc = np.full(500, 0.3)
    walk = nm.simulate_phase_walk(inc, 100, seed=0)
    assert np.allclose(np.mod(np.diff(walk), 1.0), 0.3)


# ------------------------------------------------------------------------------- effects/design


def test_contrasts_only_pair_matched_conditions():
    conds = ["jit=0|dir=forward", "jit=3|dir=forward", "jit=3|dir=reverse"]
    assert effects.contrasts(conds, "jitter_ms") == [("jit=0|dir=forward", "jit=3|dir=forward")]
    assert effects.contrasts(conds, "direction") == [("jit=3|dir=forward", "jit=3|dir=reverse")]
    sweep = ["d=0.5|dir=forward", "d=2|dir=forward", "d=1|dir=forward"]
    assert effects.contrasts(sweep, "distance_m") == [(sweep[0], sweep[2]), (sweep[2], sweep[1])]


def test_schedule_blocks_reference_and_tags():
    sch = design.schedule([{"d": 0.5}, {"d": 1.0}, {"d": 2.0, "tx_power_db": -9}], 2, reference={"d": 1.0},
                          fixed={"rig": "rig2"})  # fmt: skip
    assert len(sch) == 6 and (sch.groupby("block").role.first() == "reference").all()
    assert "tx_power_db" not in " ".join(sch.notes) and all("rig=rig2" in n for n in sch.notes)
    assert design.mde(0.001, 0.001, 6, 5) < design.mde(0.001, 0.001, 2, 5)


def test_welch_psd_finds_a_tone_and_binned_stats_cluster_se():
    rng = np.random.default_rng(0)
    t = np.arange(4000) / 40.0
    runs = [0.01 * np.sin(2 * np.pi * 7.0 * t) + rng.normal(0, 0.01, len(t)) for _ in range(3)]
    p = ns.welch_psd(runs, 40.0, 256)
    assert ns.tone_metrics(p["f"], p["psd"])["peak_hz"] == pytest.approx(7.0, abs=0.2)
    s = _phase_samples()
    b = ns.binned_stats(s, "fp_phase", bins=8)
    assert len(b) == 8 and b["n"].sum() == len(s)


# --------------------------------------------------------------- v3: responder receptions, CIR


def _three_reception_samples(seed: int = 0, n: int = 4000) -> pd.DataFrame:
    """Errors driven by a periodic first-path term on all three receptions, per receiving board."""
    rng = np.random.default_rng(seed)
    curves = {1: (0.020, 0.012), 2: (0.010, -0.015)}  # per board: amplitudes of cos / sin at one harmonic
    frames = []
    for b in range(4):
        init, resp = (1, 2) if b % 2 == 0 else (2, 1)
        ph = {r: rng.random(n) for r in ("answer", "poll", "final")}
        w = {"answer": 0.5, "poll": 0.346, "final": 0.154}
        rx_board = {"answer": init, "poll": resp, "final": resp}

        def g(board, p):
            c, s_ = curves[board]
            return c * np.cos(2 * np.pi * p) + s_ * np.sin(2 * np.pi * p)

        err = sum(w[r] * g(rx_board[r], ph[r]) for r in ph) + rng.normal(0, 0.004, n)
        frames.append(
            pd.DataFrame(
                {
                    "batch": f"b{b}",
                    "board": init,
                    "peer": resp,
                    "err_m": err,
                    "fp_phase": ph["answer"],
                    "pl_fp_phase": ph["poll"],
                    "fn_fp_phase": ph["final"],
                    "w_ans_rx": w["answer"],
                    "w_poll_rx": w["poll"],
                    "w_final_rx": w["final"],
                }
            )  # fmt: skip
        )
    return pd.concat(frames, ignore_index=True)


def test_receiver_phase_model_explains_what_the_answer_reception_alone_cannot():
    s = _three_reception_samples()
    nm.add_phase_corrected_full(s, k=1, receptions=("answer",), suffix="ans")
    nm.add_phase_corrected_full(s, k=1, suffix="all")
    assert s["err_pc_all_m"].std() == pytest.approx(0.004, rel=0.15)  # only the noise is left
    assert s["err_pc_ans_m"].std() > 1.5 * s["err_pc_all_m"].std()  # the unobserved receptions mattered
    model = nm.ReceiverPhaseModel(k=1).fit(s)
    grid = np.linspace(0, 1, 5)
    expected = 0.020 * np.cos(2 * np.pi * grid) + 0.012 * np.sin(2 * np.pi * grid)
    assert np.allclose(model.curve(1, grid), expected, atol=0.002)  # recovers board 1's receiver curve
    # records without responder data (before v3) are skipped, not guessed
    s.loc[:100, "pl_fp_phase"] = np.nan
    nm.add_phase_corrected_full(s, k=1, suffix="chk")
    assert s["err_pc_chk_m"].iloc[:101].isna().all() and s["err_pc_chk_m"].iloc[101:].notna().all()


def test_cir_features_separate_a_clean_first_path_from_a_late_strong_tap():
    n = 32
    clean = np.zeros(n)
    clean[10] = 100.0
    obstructed = np.zeros(n)
    obstructed[10], obstructed[18] = 20.0, 100.0
    re = np.stack([clean, obstructed])
    f = physics.cir_features(re, np.zeros_like(re), fp_index=[(10 + 700) * 64] * 2, first_tap=[700, 700])
    assert f["fp_rel"].tolist() == [10.0, 10.0]
    assert f["fp_to_peak"][0] == pytest.approx(1.0) and f["fp_to_peak"][1] == pytest.approx(0.2)
    assert f["peak_minus_fp"].tolist() == [0.0, 8.0]
    assert f["late_energy"][1] == pytest.approx(0.0, abs=1e-9)  # the strong tap is the peak itself


def test_levels_are_derived_from_raw_fields_with_the_gain_step_never_from_stored_values(tmp_path):
    from uwb_lab.core import derive_diagnostics

    exp = tmp_path / "experiments"
    _write_batch(
        exp, "eeee5555", "gain step batch"
    )  # its lines store -83 / -78.5 / -4.5: the old, wrong values
    path = exp / "eeee5555" / "runs" / "r1" / "telemetry.ndjson"
    lines = path.read_text().splitlines()[:-1]
    raw = {
        "ipatov_power": 450,
        "ipatov_f1": 21000,
        "ipatov_f2": 27000,
        "ipatov_f3": 25000,
        "ipatov_accum_count": 115,
    }
    for version, steps in ((4, {"ipatov_dgc": 3}), (3, {})):
        records = [{**json.loads(line), **raw, **steps, "v": version} for line in lines]
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        ds = data.load(experiments=exp, conditions_csv=tmp_path / "c.csv")
        s = ds.samples
        expected = derive_diagnostics(records[0])  # the host's scalar derivation
        assert s["fp_gap_db"].iloc[0] == pytest.approx(expected["fp_gap_db"]) and s["fp_gap_db"].iloc[0] > 0
        if steps:
            assert s["rx_power_dbm"].iloc[0] == pytest.approx(expected["rx_power_dbm"])
            assert s["fp_power_dbm"].iloc[0] == pytest.approx(expected["fp_power_dbm"])
            assert s["rx_power_dbm"].iloc[0] == pytest.approx(s["rx_level_db"].iloc[0] + 18)
        else:  # no gain step recorded: no absolute level, but the relative level and the gap stay
            assert s["rx_power_dbm"].isna().all() and s["fp_power_dbm"].isna().all()
            assert s["rx_level_db"].notna().all() and s["pl_rx_level_db"].isna().all()
        assert not (s["rx_power_dbm"] == -83.0).any()
    levels = physics.receive_levels([0, 100, 100], [5, 0, 50], [1, 1, 1], [1, 1, 1], [1, 1, 1], [1, 1, 1])
    assert np.isnan(levels["rx_level_db"][:2]).all() and np.isfinite(
        levels["rx_level_db"][2]
    )  # no count, no power
    assert np.isnan(physics.receive_levels(100, 50, 1, 1, 1)["rx_power_dbm"]).all()  # no gain step


def test_loader_reads_v3_columns_cir_windows_and_flags_reboots(tmp_path):
    exp = tmp_path / "experiments"
    _write_batch(exp, "dddd4444", "v3 batch")
    run_dir = exp / "dddd4444" / "runs" / "r1"
    lines = (run_dir / "telemetry.ndjson").read_text().splitlines()
    out = []
    for i, line in enumerate(lines[:-1]):  # last line is the "not json" noise
        rec = json.loads(line)
        rec.update(
            pl_fp_index=47_000 + i, pl_accum=459, pl_power=700, pl_f1=3e4, pl_f2=3e4, pl_f3=2e4,
            fn_fp_index=47_100 + i, fn_accum=459, fn_power=700, fn_f1=3e4, fn_f2=3e4, fn_f3=2e4,
            temp_init_cdeg=3000, temp_init_c=30.0, temp_resp_c=31.5,
            boot="aaaaaaaa" if i < 100 else "bbbbbbbb",
        )  # fmt: skip
        out.append(json.dumps(rec))
    (run_dir / "telemetry.ndjson").write_text("\n".join(out) + "\n")
    window = {"type": "cir", "v": 1, "board": 1, "seq": 5, "time_ms": 1100, "fp_index": 47_300,
              "first_tap": 732, "n": 4, "re": [1, 2, 3, 4], "im": [0, 0, 0, 0]}  # fmt: skip
    (run_dir / "cir.ndjson").write_text(json.dumps(window) + "\n")

    ds = data.load(experiments=exp, conditions_csv=tmp_path / "c.csv")
    s = ds.samples
    assert s["has_v3"].all() and s["pl_fp_phase"].between(0, 1).all()
    assert set(s["temp_b1_c"].unique()) == {
        30.0,
        31.5,
    }  # initiator value, then responder value after the swap
    assert np.allclose(s["w_ans_rx"] + s["w_poll_rx"] + s["w_final_rx"], 1.0)
    q = data.run_quality(ds, min_samples=50)
    assert (q["reboots"] == 1).all() and not q["ok"].any()  # boot id changed inside the run
    cir = data.load_cir(ds)
    assert len(cir) == 1 and cir["re"].iloc[0] == [1, 2, 3, 4] and cir["err_m"].notna().all()


def test_receiver_phase_model_splits_terms_by_reception_and_tests_curve_sharing():
    s = _three_reception_samples()
    model = nm.ReceiverPhaseModel(k=1).fit(s)
    parts = model.terms(s)
    assert np.allclose(sum(parts.values()), model.phase_term(s))
    # the responder receptions carry weight 0.346 + 0.154 = 0.5 of the range, the initiator's answer 0.5
    assert parts["poll"].std() > parts["final"].std() > 0
    separate = nm.ReceiverPhaseModel(k=1, share=False).fit(s)
    grid = np.linspace(0, 1, 5)
    assert np.allclose(separate.curve(1, grid, "answer"), separate.curve(1, grid, "poll"), atol=0.003)
    assert np.allclose(sum(separate.terms(s).values()), separate.phase_term(s))


def _locked_exchanges(
    n: int = 60_000, seed: int = 0, tof_dtu: float = 426.4, ppm: float = 2.8, noise: float = 0.05
):
    """Exchanges with the three reception phases tied by the DS-TWR locks and the estimator's bias as error.

    True sub-tap positions: ANSWER uniform, POLL and FINAL tied to it by ``2 ToF + e da`` / ``2 ToF - e db``.
    Receiver noise (taps) moves the position the estimator sees; the estimator maps it with a fixed biased
    function. The range error is ``kappa * sum_k w_k (P_k - tau_k)`` and the intervals carry the phases.
    """
    rng = np.random.default_rng(seed)
    bias = lambda u: 0.08 * np.sin(2 * np.pi * (u - 0.05)) + 0.02 * np.sin(4 * np.pi * (u - 0.05))  # noqa: E731
    da = 83_180_000 + rng.integers(-5000, 5000, n)
    db = 186_630_000 + rng.integers(-5000, 5000, n)
    tau = {"answer": rng.random(n)}
    tau["poll"] = (tof_dtu + ppm * 1e-6 * da) / 64 - tau["answer"]
    tau["final"] = (tof_dtu - ppm * 1e-6 * db) / 64 - tau["answer"]
    est = {k: ((v := (t % 1.0) + rng.normal(0, noise, n)) + bias(v)) % 1.0 for k, t in tau.items()}
    w = {"answer": 0.5, "poll": 0.35, "final": 0.15}
    err = phase.KAPPA_M * sum(w[k] * (((est[k] - tau[k]) + 0.5) % 1.0 - 0.5) for k in w)
    ph = {k: np.minimum((v * 64).astype(int), 63) for k, v in est.items()}
    return pd.DataFrame(
        {
            "board": 1, "peer": 2, "unit": "u", "err_m": err,
            "ipatov_fp_index": 64 * 740 + ph["answer"], "da_dtu": 64 * (da // 64) - ph["poll"],
            "rb_dtu": 64 * 3_000_000 + ph["final"], "db_dtu": db, "ra_dtu": da + tof_dtu,
            "pl_fp_index": 64 * 741 + ph["poll"], "fn_fp_index": 64 * 742 + ph["final"], "clock_ppm": ppm,
            "w_ans_rx": w["answer"], "w_poll_rx": w["poll"], "w_final_rx": w["final"],
        }
    )  # fmt: skip


def test_phase_bins_are_the_logged_phases_and_match_the_timestamps():
    s = _locked_exchanges(1000)
    b = phase.phase_bins(s)
    assert (b["ph_answer"] == s["ipatov_fp_index"] % 64).all()
    assert (b["ph_poll"] == s["pl_fp_index"] % 64).all() and (b["ph_final"] == s["fn_fp_index"] % 64).all()
    ts = phase.timestamp_phases(s)  # the sub-tap part of the intervals is the same phase (no clock step here)
    assert (ts["ts_poll"] == b["ph_poll"]).all() and (ts["ts_final"] == b["ph_final"]).all()
    with pytest.raises(ValueError):
        phase.phase_bins(s.assign(pl_fp_index=np.nan))  # records before v3
    with pytest.raises(ValueError):
        phase.add_equalised(s.assign(batch="only"), mode="other")


def test_equalisation_recovers_a_known_bias_even_with_receiver_noise():
    f = lambda x: 0.08 * np.sin(2 * np.pi * (x - 0.05)) + 0.02 * np.sin(4 * np.pi * (x - 0.05))  # noqa: E731
    for noise in (0.0, 0.12):  # noise enters before the estimator and leaves the position uniform
        t = phase.toy_pixel_locking(f, noise_taps=noise, n=300_000)
        assert np.corrcoef(t["truth"], t["recovered"])[0, 1] > 0.999
        assert np.ptp(t["recovered"]) == pytest.approx(np.ptp(t["truth"]), rel=0.03)
    assert abs(phase.implied_bias_taps(np.arange(64).repeat(50)).max()) < 1e-9  # uniform phase: no bias


def test_pixel_lock_removes_the_phase_error_without_using_the_error():
    s = _locked_exchanges()
    lock = phase.PixelLock(smooth=0).fit(s)
    term = lock.term_m(s)
    fit = phase.scale_check(s["err_m"].to_numpy(), term)
    assert fit["scale"] == pytest.approx(1.0, abs=0.1)  # the table has the physical scale, nothing was fitted
    assert (s["err_m"] - term).std() < 0.8 * s["err_m"].std()
    parts = lock.terms(s)
    assert parts["answer"].std() > parts["poll"].std() > parts["final"].std()
    # another origin of the phase (same for every reception, as it is for logged phases) does not matter
    moved = s.assign(**{c: s[c] + 11 for c in ("ipatov_fp_index", "pl_fp_index", "fn_fp_index")})
    assert np.allclose(phase.PixelLock(smooth=0).fit(moved).term_m(moved), term, atol=1e-9)
    assert set(lock.to_dict()["tables"]) == {"b1", "b2"}  # one table per receiving board


def test_the_locks_give_two_tof_from_the_intervals():
    s = _locked_exchanges(2000)
    da, db = s["da_dtu"].to_numpy(), s["db_dtu"].to_numpy()
    rb = db / (1 + 2.8e-6) + 426.4  # responder round of an exchange with the same clock offset
    s = s.assign(ra_dtu=da * (1 + 2.8e-6) + 426.4 * (1 + 2.8e-6), rb_dtu=rb)
    s["clock_ppm"] = physics.clock_offset_ppm(s["ra_dtu"], s["rb_dtu"], s["da_dtu"], s["db_dtu"])
    res = phase.lock_residual(s)
    assert abs(np.median(res["two_tof_ap"]) - 426.4) < 1.0 and abs(np.median(res["two_tof_af"]) - 426.4) < 1.0


def _edge_exchanges(n: int = 24_000, seed: int = 0) -> pd.DataFrame:
    """Exchanges whose error is the weighted sum over the three receptions of one function of their edge
    shape and gap, plus a batch offset and noise; the CIR amplitudes are built from the shape ratios."""
    rng = np.random.default_rng(seed)
    g = lambda x, y, gap: 0.04 * x - 0.03 * y - 0.01 * (gap - 1.7) + 0.02 * x * (gap - 1.7)  # noqa: E731
    w = {"answer": 0.5, "poll": 0.35, "final": 0.15}
    cols, err = {}, np.zeros(n)
    for r, (prefix, gap_col) in phase._EDGE.items():
        x, y, gap = rng.normal(0.26, 0.15, n), rng.normal(-0.06, 0.13, n), rng.normal(1.7, 0.4, n)
        f1 = np.exp(rng.normal(9, 0.3, n))
        cols.update(
            {f"{prefix}1": f1, f"{prefix}2": f1 * np.exp(x), f"{prefix}3": f1 * np.exp(x + y), gap_col: gap}
        )
        err += w[r] * g(x, y, gap)
    batch = np.arange(n) % 4
    return pd.DataFrame(
        {
            **cols, "board": 1, "peer": 2, "batch": [f"b{i}" for i in batch], "unit": "u",
            "err_m": err + 0.01 * batch + rng.normal(0, 0.002, n),
            "w_ans_rx": w["answer"], "w_poll_rx": w["poll"], "w_final_rx": w["final"],
        }
    )  # fmt: skip


def test_edge_features_are_the_gain_free_shape_of_each_reception():
    s = _edge_exchanges(500)
    f = phase.edge_features(s)
    assert np.allclose(f["poll_x"], np.log(s["pl_f2"] / s["pl_f1"])) and np.allclose(
        f["final_y"], np.log(s["fn_f3"] / s["fn_f2"])
    )
    assert np.allclose(f["answer_gap"], s["fp_gap_db"])
    scaled = s.assign(
        ipatov_f1=4 * s["ipatov_f1"], ipatov_f2=4 * s["ipatov_f2"], ipatov_f3=4 * s["ipatov_f3"]
    )
    assert np.allclose(
        phase.edge_features(scaled)[["answer_x", "answer_y"]], f[["answer_x", "answer_y"]]
    )  # gain cancels


def test_edge_model_is_learnt_on_other_batches_and_splits_terms_by_reception():
    s = _edge_exchanges()
    phase.add_edge_corrected(s, degree=3)
    noise = 0.002  # what _edge_exchanges adds to the error
    assert phase.pooled_sigma(s, "err_m") > 2 * noise
    assert phase.pooled_sigma(s, "err_edge_m") < 1.2 * noise  # recovered on held-out batches
    model = phase.EdgeModel(degree=3).fit(s)
    parts = model.terms(s)
    assert np.allclose(sum(parts.values()), model.term_m(s) + model.center)
    assert abs(model.term_m(s).mean()) < 1e-9  # the level of the fit is free: zero mean on the training data
    assert parts["answer"].std() > parts["poll"].std() > parts["final"].std() > 0  # weights 0.5 / 0.35 / 0.15
    assert len(model.to_dict()["coefficients"]["b1"]) == 19  # monomials of degree <= 3 in three features
    answer_only = phase.EdgeModel(degree=3, receptions=("answer",)).fit(s)
    assert set(answer_only.terms(s)) == {"answer"}
    separate = phase.EdgeModel(degree=3, share=False).fit(s)
    assert set(separate.to_dict()["coefficients"]) == {f"b{b}/{r}" for b in (1, 2) for r in phase.RECEPTIONS}
    assert phase.pooled_sigma(s.assign(e=s["err_m"] - separate.term_m(s)), "e") < 1.2 * noise
    with pytest.raises(ValueError):
        phase.add_edge_corrected(s.assign(batch="only"))
