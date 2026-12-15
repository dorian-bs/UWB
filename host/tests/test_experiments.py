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


def sweep_input(**changes):
    from uwb_lab.experiments import BatchInput, SweepInput
    from uwb_lab.radio import TX_POWER_PRESETS

    values = {
        "batch": BatchInput(name="Sweep", duration_s=10),
        "channel": [5],
        "preamble": [128],
        "data_rate": [850],
        "tx_power": [TX_POWER_PRESETS[0]],
        "sampling_hz": [10],
    }
    return SweepInput(**(values | changes))


def test_sweep_plan_covers_every_combination_once():
    from uwb_lab.experiments import combination_label, sweep_plan
    from uwb_lab.radio import TX_POWER_PRESETS

    payload = sweep_input(
        channel=[5, 9], preamble=[64, 128, 128], tx_power=TX_POWER_PRESETS[:2], sampling_hz=[1, 10]
    )
    plan = sweep_plan(payload)
    assert len(plan) == 2 * 2 * 1 * 2 * 2
    assert len({config.model_dump_json() for config in plan}) == len(plan)
    assert combination_label(plan[0]) == "ch5 pre64 850k 0dB 1Hz"
    assert {config.channel for config in plan} == {5, 9}


def test_shuffled_sweep_runs_the_same_combinations():
    from uwb_lab.experiments import sweep_plan

    base = sweep_input(channel=[5, 9], preamble=[64, 128, 256], sampling_hz=[1, 2, 5])
    shuffled = base.model_copy(update={"shuffle": True})
    assert sorted(c.model_dump_json() for c in sweep_plan(shuffled)) == sorted(
        c.model_dump_json() for c in sweep_plan(base)
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"channel": []},
        {"channel": [7]},
        {"preamble": [100]},
        {"tx_power": [0x12345678]},
        {"sampling_hz": [100]},
        {"sampling_hz": [50], "jitter_ms": 15},
        {
            "preamble": [64, 128, 256, 512, 1024],
            "sampling_hz": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
            "channel": [5, 9],
            "data_rate": [850, 6800],
        },
    ],
)
def test_sweep_rejects_unusable_selections(changes):
    from uwb_lab.experiments import sweep_plan

    with pytest.raises(ValueError):
        sweep_plan(sweep_input(**changes))


def test_sweep_cannot_wait_for_manual_starts():
    from uwb_lab.experiments import BatchInput

    with pytest.raises(ValidationError):
        sweep_input(batch=BatchInput(manual_start=True))


class FakeBatches:
    def __init__(self, outcomes):
        self.active = False
        self.meta = None
        self.outcomes = list(outcomes)
        self.started = []

    async def start(self, payload, info):
        import asyncio

        self.started.append((payload.name, info))
        self.active = True
        self.meta = {"batch_id": f"b{len(self.started)}", "outcome": None, "error": None}

        async def finish():
            await asyncio.sleep(0.01)
            self.meta["outcome"] = self.outcomes.pop(0)
            self.active = False

        asyncio.create_task(finish())
        return {"batch_id": self.meta["batch_id"]}


def run_sweep(outcomes, payload, apply=None, stop_after=None):
    import asyncio

    from uwb_lab.experiments import SweepRunner, sweep_plan

    batches = FakeBatches(outcomes)
    applied = []

    async def apply_radio(config):
        applied.append(config.channel)
        if apply:
            await apply(config)

    async def scenario():
        sweep = SweepRunner(batches, apply_radio=apply_radio, start_batch=batches.start)
        sweep.start(payload, sweep_plan(payload))
        if stop_after is not None:
            while len(batches.started) < stop_after:
                await asyncio.sleep(0.005)
            sweep.request_stop()
            batches.outcomes[:] = ["stopped"]
        await sweep.task
        return sweep

    return asyncio.run(scenario()), batches, applied


def test_sweep_applies_each_combination_before_its_batch():
    sweep, batches, applied = run_sweep(["completed"] * 3, sweep_input(preamble=[64, 128, 256]))
    assert sweep.outcome == "completed" and not sweep.active
    assert applied == [5, 5, 5]
    names = [name for name, _ in batches.started]
    assert names[0] == "Sweep [1/3] ch5 pre64 850k 0dB 10Hz"
    assert [info["index"] for _, info in batches.started] == [1, 2, 3]
    assert len({info["sweep_id"] for _, info in batches.started}) == 1
    assert [r["outcome"] for r in sweep.status()["results"]] == ["completed"] * 3


def test_failed_combination_does_not_end_the_sweep():
    sweep, _, _ = run_sweep(["failed", "completed"], sweep_input(preamble=[64, 128]))
    assert sweep.outcome == "completed"
    assert [r["outcome"] for r in sweep.results] == ["failed", "completed"]


def test_stopping_during_a_batch_skips_the_rest():
    sweep, batches, _ = run_sweep(["completed"] * 3, sweep_input(preamble=[64, 128, 256]), stop_after=1)
    assert sweep.outcome == "stopped"
    assert len(batches.started) == 1


def test_radio_failure_ends_the_sweep_with_its_reason():
    from uwb_lab.radio import ControlError

    async def refuse(config):
        raise ControlError("readback mismatch")

    sweep, batches, _ = run_sweep([], sweep_input(preamble=[64, 128]), apply=refuse)
    assert sweep.outcome == "failed" and "readback mismatch" in sweep.error
    assert batches.started == []
