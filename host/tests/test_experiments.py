from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from uwb_lab.core import LabState, SessionRecorder


def sample(seq=1, valid=True):
    return {
        "type": "range",
        "v": 1,
        "board": 1,
        "peer": 2,
        "seq": seq,
        "time_ms": seq * 100,
        "raw_m": 2.01,
        "corrected_m": 2.02,
        "valid": valid,
        "expected_m": 2.0,
        "prior_revision": 1,
        "host_time": "2026-10-17T10:00:00+00:00",
    }


def setup_runner(tmp_path):
    from uwb_lab.experiments import BatchRunner

    clock = [0.0]
    state = LabState()
    prior = state.set_prior({"mode": "distance", "distance_m": 2.0})
    runner = BatchRunner(tmp_path, SessionRecorder(tmp_path), clock=lambda: clock[0])
    return runner, clock, prior


def test_batch_deadlines_interval_retention_and_reload(tmp_path):
    from uwb_lab.experiments import BatchInput, BatchRunner

    runner, clock, prior = setup_runner(tmp_path)
    runner.start(
        BatchInput(name="LOS", duration_s=10, run_count=2, interval_s=3),
        source="demo",
        prior=prior,
        radio_snapshot=None,
    )
    batch_id = runner.status()["batch_id"]
    for seq in range(1, 2006):
        runner.record_sample(sample(seq))
    clock[0] = 10
    runner.record_sample(sample(2006))
    assert runner.status()["phase"] == "interval"
    clock[0] = 13
    runner.record_sample(sample(2007))
    assert runner.status()["run_index"] == 2
    clock[0] = 23
    runner.advance()
    assert runner.status()["outcome"] == "completed"
    saved = runner.load_batch(batch_id)
    assert [run["state"] for run in saved["runs"]] == ["completed", "completed"]
    assert saved["runs"][0]["summary"]["count"] == 2005
    path = tmp_path / "experiments" / batch_id
    assert len((path / "intervals.ndjson").read_text().splitlines()) == 1
    assert len((path / saved["runs"][0]["session"] / "telemetry.ndjson").read_text().splitlines()) == 2005
    fresh = BatchRunner(tmp_path, SessionRecorder(tmp_path))
    assert fresh.load_batch(batch_id)["outcome"] == "completed"


def test_interruption_and_no_samples_preserve_outcomes(tmp_path):
    from uwb_lab.experiments import BatchInput

    runner, clock, prior = setup_runner(tmp_path)
    config = BatchInput(duration_s=5, run_count=3, interval_s=0)
    runner.start(config, source="demo", prior=prior, radio_snapshot=None)
    runner.record_sample(sample())
    clock[0] = 5
    runner.advance()
    runner.record_sample(sample(2))
    runner.request_stop("interrupted", "Disconnected")
    runner.advance()
    saved = runner.load_batch(runner.status()["batch_id"])
    assert [run["state"] for run in saved["runs"]] == ["completed", "incomplete", "not_executed"]
    run_path = tmp_path / "experiments" / saved["batch_id"] / saved["runs"][1]["session"]
    assert not json.loads((run_path / "manifest.json").read_text())["completed"]
    runner.start(config, source="demo", prior=prior, radio_snapshot=None)
    clock[0] = 10
    runner.advance()
    assert runner.status()["outcome"] == "failed"
    assert "No valid" in runner.status()["error"]


def test_input_validation_and_safe_ids(tmp_path):
    from uwb_lab.experiments import BatchInput

    for fields in (
        {"duration_s": 0},
        {"duration_s": float("nan")},
        {"run_count": True},
        {"run_count": 1.5},
        {"interval_s": -1},
    ):
        with pytest.raises(ValidationError):
            BatchInput(**fields)
    runner, _, _ = setup_runner(tmp_path)
    with pytest.raises(ValueError):
        runner.load_batch("../escape")


def test_prior_write_failure_releases_shared_recorder(tmp_path, monkeypatch):
    from uwb_lab.experiments import BatchInput

    runner, _, prior = setup_runner(tmp_path)

    def fail_prior(value):
        raise OSError("prior write failed")

    monkeypatch.setattr(runner.recorder, "record_prior", fail_prior)
    with pytest.raises(OSError, match="prior write"):
        runner.start(BatchInput(), source="demo", prior=prior, radio_snapshot=None)
    assert not runner.active
    assert not runner.recorder.active
    assert runner.meta["runs"][0]["state"] == "failed"


def test_manifest_failure_does_not_crash_supervisor(tmp_path, monkeypatch):
    import asyncio

    from uwb_lab.experiments import BatchInput

    runner, clock, prior = setup_runner(tmp_path)
    runner.start(BatchInput(duration_s=1), source="demo", prior=prior, radio_snapshot=None)
    runner.record_sample(sample())

    def fail_manifest():
        raise OSError("manifest disk failure")

    monkeypatch.setattr(runner, "_persist", fail_manifest)
    clock[0] = 1
    asyncio.run(runner.supervise())
    assert not runner.active
    assert runner.status()["outcome"] == "failed"
    assert "disk failure" in runner.status()["error"]


def test_failed_session_finalization_never_marks_run_completed(tmp_path, monkeypatch):
    import asyncio

    from uwb_lab import core
    from uwb_lab.experiments import BatchInput

    runner, clock, prior = setup_runner(tmp_path)
    runner.start(BatchInput(duration_s=1, run_count=2), source="demo", prior=prior, radio_snapshot=None)
    session = runner.recorder.session_dir
    original = core.write_json_atomic

    def fail_session_manifest(path, value):
        if path == session / "manifest.json":
            raise OSError("session finalization disk error")
        original(path, value)

    monkeypatch.setattr(core, "write_json_atomic", fail_session_manifest)
    runner.record_sample(sample())
    clock[0] = 1
    asyncio.run(runner.supervise())
    batch = runner.load_batch(runner.status()["batch_id"])
    assert batch["outcome"] == "failed"
    assert batch["runs"][0]["state"] == "failed"
    assert "session finalization" in batch["runs"][0]["reason"]
    assert batch["runs"][0]["session"] is not None
    assert batch["runs"][1]["state"] == "not_executed"
    assert not runner.recorder.active


def test_start_delay_and_manual_runs(tmp_path):
    from uwb_lab.experiments import BatchInput

    runner, clock, prior = setup_runner(tmp_path)
    runner.start(
        BatchInput(duration_s=10, run_count=2, interval_s=0, start_delay_s=5, manual_start=True),
        source="demo",
        prior=prior,
        radio_snapshot=None,
    )
    assert runner.status()["phase"] == "waiting"
    clock[0] = 100
    runner.record_sample(sample(1))
    assert runner.status()["phase"] == "waiting"
    runner.begin_waiting_run()
    assert runner.status()["phase"] == "delay"
    clock[0] = 104
    runner.advance()
    assert runner.status()["phase"] == "delay"
    clock[0] = 105
    runner.record_sample(sample(2))
    assert runner.status()["phase"] == "recording"
    clock[0] = 115
    runner.record_sample(sample(3))
    status = runner.status()
    assert (status["phase"], status["run_index"]) == ("waiting", 2)
    runner.stop("stopped", "test")


def test_start_delay_automatic(tmp_path):
    from uwb_lab.experiments import BatchInput

    runner, clock, prior = setup_runner(tmp_path)
    runner.start(
        BatchInput(duration_s=10, run_count=1, start_delay_s=5),
        source="demo",
        prior=prior,
        radio_snapshot=None,
    )
    assert runner.status()["phase"] == "delay"
    clock[0] = 5
    runner.advance()
    assert runner.status()["phase"] == "recording"
    runner.stop("stopped", "test")


def test_repeated_batch_name_gets_a_number(tmp_path):
    from uwb_lab.experiments import BatchInput

    runner, _clock, prior = setup_runner(tmp_path)
    names = []
    for name in ("LOS", "LOS", "LOS", "NLOS"):
        runner.start(
            BatchInput(name=name, duration_s=10, run_count=1), source="demo", prior=prior, radio_snapshot=None
        )
        names.append(runner.load_batch(runner.status()["batch_id"])["config"]["name"])
        runner.stop("stopped", None)
    assert names == ["LOS", "LOS 2", "LOS 3", "NLOS"]


def test_batches_are_listed_newest_first(tmp_path):
    root = tmp_path / "experiments"
    for batch_id, day in [("ffff", "01"), ("0000", "03"), ("8888", "02")]:
        manifest = {"batch_id": batch_id, "started_at": f"2026-11-{day}T10:00:00+00:00"}
        (root / batch_id).mkdir(parents=True)
        (root / batch_id / "manifest.json").write_text(json.dumps(manifest))
    runner, _, _ = setup_runner(tmp_path)
    runner.load_batch = lambda batch_id: json.loads((root / batch_id / "manifest.json").read_text())
    assert [b["batch_id"] for b in runner.list_batches()] == ["0000", "8888", "ffff"]


def test_sample_yield_compares_recorded_samples_with_the_configured_rate():
    from uwb_lab.experiments import sample_yield_pct

    batch = {"radio": {"boards": {"tx": {"state": {"period_ms": 100}}}}}
    runs = [{"sample_count": 50, "duration_s": 10}, {"sample_count": 100, "duration_s": 10}]
    runs.append({"sample_count": 3})
    assert sample_yield_pct(batch, runs[:1]) == pytest.approx(50)
    assert sample_yield_pct(batch, runs) == pytest.approx(75)
    assert sample_yield_pct({}, runs) is None


def direction_runner(tmp_path):
    from uwb_lab.experiments import BatchRunner

    clock = [0.0]
    current = ["forward"]

    async def swap():
        current[0] = "reverse" if current[0] == "forward" else "forward"
        return current[0]

    state = LabState()
    prior = state.set_prior({"mode": "distance", "distance_m": 2.0})
    runner = BatchRunner(
        tmp_path, SessionRecorder(tmp_path), clock=lambda: clock[0], direction=lambda: current[0], swap=swap
    )
    return runner, clock, prior, current


def test_zero_swaps_alternates_direction_between_runs(tmp_path):
    import asyncio

    from uwb_lab.experiments import BatchInput

    runner, clock, prior, current = direction_runner(tmp_path)
    runner.start(
        BatchInput(duration_s=10, run_count=3, interval_s=0, swaps_per_run=0),
        source="demo",
        prior=prior,
        radio_snapshot=None,
    )
    seen = []
    for seq in range(1, 4):
        asyncio.run(runner._change_direction())
        assert runner.phase == "recording"
        runner.record_sample(sample(seq) | {"direction": current[0]})
        seen.append(current[0])
        clock[0] += 10
        runner.advance()
        runner.advance()
    assert seen == ["forward", "reverse", "forward"]
    saved = runner.load_batch(runner.status()["batch_id"])
    assert [run["direction"] for run in saved["runs"]] == ["forward", "reverse", "forward"]


def test_bidirectional_run_swaps_in_run_and_summarises_each_direction(tmp_path):
    import asyncio

    from uwb_lab.experiments import BatchInput

    runner, clock, prior, current = direction_runner(tmp_path)
    runner.start(
        BatchInput(duration_s=20, run_count=1, swaps_per_run=1),
        source="demo",
        prior=prior,
        radio_snapshot=None,
    )
    for seq in range(5):
        runner.record_sample(sample(seq + 1) | {"direction": current[0], "corrected_m": 2.10})
    clock[0] = 10
    asyncio.run(runner._change_direction())
    for seq in range(5):
        runner.record_sample(sample(seq + 10) | {"direction": current[0], "corrected_m": 2.00})
    run = runner.meta["runs"][0]
    assert run["swaps"] == 1
    assert run["direction_summaries"]["forward"]["corrected_m"]["bias_m"] == pytest.approx(0.10)
    assert run["direction_summaries"]["reverse"]["corrected_m"]["bias_m"] == pytest.approx(0.0)
    assert run["direction_offset_m"] == pytest.approx(0.10)
    clock[0] = 19  # the requested swaps are done
    asyncio.run(runner._change_direction())
    assert run["swaps"] == 1


def test_swaps_per_run_must_be_odd_and_leave_five_seconds():
    from pydantic import ValidationError

    from uwb_lab.experiments import BatchInput

    assert BatchInput(duration_s=60, swaps_per_run=5).swaps_per_run == 5
    assert BatchInput(duration_s=1, swaps_per_run=-1).swaps_per_run == -1
    for swaps, duration in ((2, 60), (7, 20)):
        with pytest.raises(ValidationError):
            BatchInput(duration_s=duration, swaps_per_run=swaps)
