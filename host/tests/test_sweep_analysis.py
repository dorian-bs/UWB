from __future__ import annotations

import importlib
import json
import math
from pathlib import Path

import numpy as np
import pytest

from uwb_lab.sweep_analysis import analyse_sweep, batch_settings, effective_samples, list_sweeps

SWEEP_ID = "a" * 32


def write_sweep(root: Path, combinations: list[dict], *, sweep_id: str = SWEEP_ID) -> None:
    """One batch per combination; each holds two runs of AR(1) residuals with the stated σ (m) and bias."""
    rng = np.random.default_rng(3)
    for index, combo in enumerate(combinations, start=1):
        batch_id = f"batch{index:02d}-{sweep_id[:6]}"
        directory = root / batch_id
        runs = []
        for number in range(2):
            run_id = f"run-{number + 1:04d}"
            session = directory / "runs" / run_id
            session.mkdir(parents=True)
            count = combo.get("n", 400)
            noise = np.zeros(count)
            drive = rng.normal(0, combo["sigma"] * math.sqrt(1 - combo.get("phi", 0) ** 2), count)
            for step in range(1, count):
                noise[step] = combo.get("phi", 0) * noise[step - 1] + drive[step]
            with (session / "telemetry.ndjson").open("w") as stream:
                for step, value in enumerate(noise):
                    residual = combo.get("bias", 0.0) + value
                    # Raw receiver fields: 1000 symbols accumulated, gain step 2 (none: a v3 record), level
                    # -80 dBm (+ the combination's offset). The derived values stored next to them are
                    # wrong on purpose: the analysis must derive them again.
                    power = round(
                        1000**2
                        / 2**21
                        * 10 ** ((-80 + combo.get("rx", 0.0) - 6 * (combo.get("dgc") or 2) + 121.7) / 10)
                    )
                    sample = {"type": "range", "v": 4, "board": 1, "seq": step, "time_ms": step * 25,
                              "valid": True, "raw_m": 2.0 + residual, "corrected_m": 2.0 + residual,
                              "expected_m": 2.0, "ipatov_power": power, "ipatov_f1": 22000,
                              "ipatov_f2": 22000, "ipatov_f3": 22000, "ipatov_accum_count": 1000,
                              "rx_power_dbm": 0.0, "fp_gap_db": 0.0}  # fmt: skip
                    if combo.get("dgc", 2) is None:
                        sample["v"] = 3
                    else:
                        sample["ipatov_dgc"] = combo.get("dgc", 2)
                    stream.write(json.dumps(sample) + "\n")
            runs.append({"run_id": run_id, "state": "completed", "session": f"runs/{run_id}",
                         "sample_count": count, "duration_s": count * 0.025})  # fmt: skip
        (directory / "manifest.json").write_text(json.dumps({
            "batch_id": batch_id, "outcome": combo.get("outcome", "completed"), "error": combo.get("error"),
            "started_at": f"2026-12-01T10:0{index}:00+00:00", "radio": None,
            "config": {"name": f"Sweep [{index}/{len(combinations)}] {combo['label']}"},
            "sweep": {"sweep_id": sweep_id, "index": index, "total": len(combinations)},
            "runs": runs if combo.get("n", 400) else [],
        }))  # fmt: skip


def load(root: Path) -> list[dict]:
    return [json.loads(path.read_text()) for path in sorted(root.glob("*/manifest.json"))]


GRID = [
    {"label": "ch9 pre128 6.8M 0dB 10Hz", "sigma": 0.010, "bias": 0.002},
    {"label": "ch9 pre128 6.8M -12dB 10Hz", "sigma": 0.010, "bias": -0.004},
    {"label": "ch9 pre512 6.8M 0dB 10Hz", "sigma": 0.030, "bias": 0.002},
    {"label": "ch9 pre512 6.8M -12dB 10Hz", "sigma": 0.030, "bias": 0.003},
]


def test_settings_come_from_the_radio_snapshot_or_else_the_batch_name():
    from uwb_lab.radio import TX_POWER_PRESETS

    named = {"config": {"name": "x [2/4] ch5 pre64 850k -9dB 2.5Hz"}}
    assert batch_settings(named) == {
        "channel": 5,
        "preamble": 64,
        "data_rate": 850,
        "tx_power_db": -9,
        "rate_hz": 2.5,
    }
    state = {
        "channel": 9,
        "preamble": 512,
        "data_rate": 6800,
        "tx_power": TX_POWER_PRESETS[2],
        "period_ms": 25,
    }
    snapshot = {"config": {"name": "no label"}, "radio": {"boards": {"tx": {"state": state}}}}
    assert batch_settings(snapshot) == {
        "channel": 9,
        "preamble": 512,
        "data_rate": 6800,
        "tx_power_db": -6,
        "rate_hz": 40.0,
    }
    assert set(batch_settings({"config": {"name": "plain"}}).values()) == {None}


def test_effective_samples_follow_the_autocorrelation():
    rng = np.random.default_rng(1)
    white = rng.normal(size=4000)
    assert effective_samples(white) > 0.8 * len(white)
    correlated = np.zeros(20000)
    for step, drive in enumerate(rng.normal(size=20000)):
        correlated[step] = 0.8 * correlated[step - 1] + drive if step else drive
    # tau of an AR(1) process is (1 + phi) / (1 - phi) = 9
    assert len(correlated) / effective_samples(correlated) == pytest.approx(9, rel=0.25)
    assert effective_samples(np.arange(5.0)) == 5


def test_sweep_metrics_recover_the_known_noise_and_name_the_setting_that_matters(tmp_path):
    write_sweep(tmp_path, GRID)
    data = analyse_sweep(load(tmp_path), lambda batch_id: tmp_path / batch_id)
    rows = data["combinations"]
    assert [row["index"] for row in rows] == [1, 2, 3, 4]
    assert [row["sigma_mm"] for row in rows] == pytest.approx([10, 10, 30, 30], rel=0.12)
    assert [row["bias_mm"] for row in rows] == pytest.approx([2, -4, 2, 3], abs=2)
    assert (
        rows[0]["n"] == 800
        and rows[0]["runs"] == 2
        and rows[0]["rx_power_dbm"] == pytest.approx(-80, abs=0.1)
    )
    assert rows[0]["rate_hz_observed"] == pytest.approx(40)
    assert rows[0]["sigma_1s_mm"] == pytest.approx(rows[0]["sigma_mm"] * math.sqrt(rows[0]["tau"] / 40))
    assert [factor["key"] for factor in data["factors"]] == ["preamble", "tx_power_db"]
    assert {item["key"] for item in data["fixed"]} == {"channel", "data_rate", "rate_hz"}
    lever = data["effects"]["sigma_mm"][0]
    assert lever["factor"] == "preamble" and lever["share"] > 0.95
    assert lever["span"] == pytest.approx(3, rel=0.15)
    assert [level["label"] for level in lever["levels"]] == ["128", "512"]
    assert data["effects"]["sigma_mm"][1]["share"] < 0.05
    assert data["warnings"] == []
    json.dumps(data, allow_nan=False)


def test_correlated_readings_cost_precision_at_the_same_spread(tmp_path):
    write_sweep(tmp_path, [
        {"label": "ch5 pre128 850k 0dB 40Hz", "sigma": 0.02, "n": 3000},
        {"label": "ch5 pre128 850k 0dB 10Hz", "sigma": 0.02, "n": 3000, "phi": 0.8},
    ])  # fmt: skip
    white, slow = analyse_sweep(load(tmp_path), lambda batch_id: tmp_path / batch_id)["combinations"]
    assert white["sigma_mm"] == pytest.approx(slow["sigma_mm"], rel=0.15)
    assert slow["tau"] > 4 * white["tau"]
    assert slow["lag1"] == pytest.approx(0.8, abs=0.1)
    assert slow["sigma_1s_mm"] > white["sigma_1s_mm"]


def test_received_power_needs_the_gain_step_and_ignores_stored_levels(tmp_path):
    write_sweep(tmp_path, [
        {"label": "ch5 pre128 850k 0dB 10Hz", "sigma": 0.01, "dgc": 4, "rx": -6.0},
        {"label": "ch5 pre128 850k -12dB 10Hz", "sigma": 0.01, "dgc": None},
    ])  # fmt: skip
    gain_step, old_record = analyse_sweep(load(tmp_path), lambda batch_id: tmp_path / batch_id)[
        "combinations"
    ]
    assert gain_step["rx_power_dbm"] == pytest.approx(-86, abs=0.1)
    assert old_record["rx_power_dbm"] is None and old_record["fp_gap_db"] is not None


def test_a_combination_without_data_is_listed_and_warned_about(tmp_path):
    failed = {"label": "ch9 pre128 6.8M -18dB 10Hz", "n": 0, "sigma": 1, "outcome": "failed"}
    write_sweep(tmp_path, [*GRID[:2], failed | {"error": "No valid measurements in the run"}])
    data = analyse_sweep(load(tmp_path), lambda batch_id: tmp_path / batch_id)
    empty = data["combinations"][2]
    assert (
        empty["n"] == 0
        and empty["sigma_mm"] is None
        and empty["reason"] == "No valid measurements in the run"
    )
    assert data["with_data"] == 2 and data["recorded"] == 3
    assert any("No usable measurements" in warning for warning in data["warnings"])
    assert [factor["key"] for factor in data["factors"]] == ["tx_power_db"]


def test_different_expected_distances_and_unfinished_sweeps_are_flagged(tmp_path):
    write_sweep(tmp_path, GRID)
    manifests = load(tmp_path)
    manifests[3]["sweep"]["total"] = 6
    for manifest in manifests:
        manifest["sweep"]["total"] = 6
    sample = tmp_path / manifests[3]["batch_id"] / "runs" / "run-0001" / "telemetry.ndjson"
    sample.write_text(sample.read_text().replace('"expected_m": 2.0', '"expected_m": 3.0'))
    data = analyse_sweep(manifests, lambda batch_id: tmp_path / batch_id)
    text = " ".join(data["warnings"])
    assert "Expected distance differs" in text and "4 of 6 combinations" in text


def test_runs_still_recording_and_half_written_lines_are_ignored(tmp_path):
    write_sweep(tmp_path, GRID[:1])
    manifest = load(tmp_path)[0]
    manifest["runs"][1]["state"] = "recording"
    with (tmp_path / manifest["batch_id"] / "runs" / "run-0001" / "telemetry.ndjson").open("a") as stream:
        stream.write('{"type":"range","board":1,"seq":')
    data = analyse_sweep([manifest], lambda batch_id: tmp_path / batch_id)
    assert data["combinations"][0]["runs"] == 1 and data["combinations"][0]["n"] == 400


def test_sweeps_are_listed_newest_first_with_their_progress(tmp_path):
    write_sweep(tmp_path / "old", GRID[:2], sweep_id="b" * 32)
    write_sweep(tmp_path / "new", GRID[:1], sweep_id="c" * 32)
    new = next((tmp_path / "new").glob("*/manifest.json"))
    new.write_text(new.read_text().replace("2026-12-01", "2026-12-02"))
    batches = [*load(tmp_path / "old"), *load(tmp_path / "new"), {"config": {"name": "plain batch"}}]
    assert [
        (entry["sweep_id"][0], entry["name"], entry["recorded"], entry["planned"])
        for entry in list_sweeps(batches)
    ] == [
        ("c", "Sweep", 1, 1),
        ("b", "Sweep", 2, 2),
    ]


def test_sweep_routes_serve_the_analysis(client):
    runtime = importlib.import_module("uwb_lab.app").runtime
    write_sweep(runtime.experiments.root, GRID)
    listed = client.get("/api/sweeps").json()["sweeps"]
    assert [(entry["sweep_id"], entry["recorded"], entry["planned"]) for entry in listed] == [
        (SWEEP_ID, 4, 4)
    ]
    data = client.get(f"/api/sweeps/{SWEEP_ID}/analysis?field=raw_m").json()
    assert data["field"] == "raw_m" and len(data["combinations"]) == 4
    assert client.get("/api/sweeps/" + "d" * 32 + "/analysis").status_code == 404
    assert client.get(f"/api/sweeps/{SWEEP_ID}/analysis?field=nope").status_code == 422
