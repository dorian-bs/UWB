from __future__ import annotations

import importlib
import json
import time

import pytest


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/app.css",
        "/app.js",
        "/experiments.js",
        "/analysis.js",
        "/sweep_analysis.js",
        "/spectrogram.js",
        "/live_acf.js",
    ],
)
def test_dashboard_assets_are_not_cached_across_host_updates(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers.get("cache-control") == "no-store"


@pytest.mark.parametrize("retired", [{"mode": "live"}, {"window_size": 10}])
def test_analysis_api_rejects_retired_window_parameters(client, retired):
    response = client.post("/api/analysis/jobs", json={"batch_id": "unused", **retired})
    assert response.status_code == 422


def test_batch_locks_prior_and_manual_recording(client):
    assert client.post("/api/prior", json={"distance_m": 2.0}).status_code == 200
    started = client.post(
        "/api/experiments/start",
        json={
            "name": "LOS",
            "duration_s": 30,
            "run_count": 2,
            "interval_s": 5,
        },
    )
    assert started.status_code == 200
    assert client.post("/api/prior", json={"distance_m": 3.0}).status_code == 409
    assert client.post("/api/recording/start", json={"name": "manual"}).status_code == 409
    assert client.post("/api/recording/stop").status_code == 409
    assert client.post("/api/experiments/start", json={}).status_code == 409
    stopped = client.post("/api/experiments/stop")
    assert stopped.status_code == 200
    batch_id = stopped.json()["batch_id"]
    saved = client.get(f"/api/experiments/{batch_id}").json()
    assert saved["outcome"] == "stopped"
    assert saved["runs"][0]["state"] == "incomplete"
    assert client.post("/api/prior", json={"distance_m": 3.0}).status_code == 200


def test_source_disconnect_is_latched_and_archived(client):
    module = importlib.import_module("uwb_lab.app")
    client.post("/api/prior", json={"distance_m": 2.0})
    batch = client.post("/api/experiments/start", json={"duration_s": 30}).json()
    module.runtime.set_connected(False, "test disconnect")
    module.runtime.set_connected(True)
    module.runtime.experiments.advance()
    saved = client.get(f"/api/experiments/{batch['batch_id']}").json()
    assert saved["outcome"] == "interrupted"
    assert "disconnect" in saved["error"]


def test_batch_requires_prior_and_connected_source(client):
    assert client.post("/api/experiments/start", json={}).status_code == 409
    client.post("/api/prior", json={"distance_m": 2.0})
    module = importlib.import_module("uwb_lab.app")
    module.runtime.set_connected(False)
    assert client.post("/api/experiments/start", json={}).status_code == 409
    assert client.get("/api/experiments/missing").status_code == 404


def test_full_analysis_job_for_saved_run(client):
    client.post("/api/prior", json={"distance_m": 2.0})
    batch = client.post("/api/experiments/start", json={"duration_s": 30, "run_count": 1}).json()
    with client.websocket_connect("/ws") as socket:
        socket.receive_json()
        socket.receive_json()
    client.post("/api/experiments/stop")
    assert "distribution" in client.get("/api/analysis/methods").json()["methods"]
    submitted = client.post(
        "/api/analysis/jobs",
        json={
            "batch_id": batch["batch_id"],
            "scope": "batch",
            "mode": "full",
        },
    )
    assert submitted.status_code == 202
    job_id = submitted.json()["job_id"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(f"/api/analysis/jobs/{job_id}").json()
        if job["state"] not in ("queued", "running"):
            break
        time.sleep(0.01)
    assert job["state"] == "succeeded", job
    assert job["output"]["included_count"] >= 1
    assert client.get(f"/api/experiments/{batch['batch_id']}/analyses").json()["analyses"]
    saved = client.get(f"/api/experiments/{batch['batch_id']}/analyses/{job_id}")
    assert saved.status_code == 200
    assert saved.json()["output"]["provenance"] == job["output"]["provenance"]


def test_shutdown_storage_error_still_cleans_runtime(tmp_path, monkeypatch):
    import asyncio

    from uwb_lab.experiments import BatchInput

    module = importlib.import_module("uwb_lab.app")
    runtime = module.Runtime(data_dir=tmp_path)
    runtime.source = "demo"
    monkeypatch.setattr(module, "runtime", runtime)

    async def scenario():
        async with module.lifespan(module.app):
            prior = runtime.state.set_prior({"mode": "distance", "distance_m": 2.0})
            runtime.experiments.start(BatchInput(), source="demo", prior=prior, radio_snapshot=None)

            def fail_manifest():
                raise OSError("shutdown disk error")

            monkeypatch.setattr(runtime.experiments, "_persist", fail_manifest)
        assert runtime.task.done()
        assert runtime.analysis.closing
        assert runtime.experiments.status()["outcome"] == "failed"

    asyncio.run(scenario())


def test_demo_direction_swap_tags_samples():
    import asyncio

    from uwb_lab.app import Runtime

    async def scenario():
        runtime = Runtime()
        runtime.source = "demo"
        line = {
            "type": "range",
            "v": 1,
            "board": 1,
            "peer": 2,
            "seq": 1,
            "time_ms": 1,
            "raw_m": 2,
            "corrected_m": 2,
            "valid": True,
        }
        await runtime.ingest(json.dumps(line))
        assert runtime.state.samples[-1]["direction"] == "forward"
        assert await runtime.swap_direction() == "reverse"
        await runtime.ingest(json.dumps(line | {"board": 2, "peer": 1, "seq": 2}))
        assert runtime.state.samples[-1]["direction"] == "reverse"
        assert runtime.state.sequence_gaps == 0

    asyncio.run(scenario())


def sweep_request(**changes):
    return {
        "batch": {"name": "Sweep", "duration_s": 0.5, "run_count": 1, "interval_s": 0},
        "channel": [5, 9],
        "preamble": [128],
        "data_rate": [850],
        "tx_power": [0xFEFEFEFE],
        "sampling_hz": [10],
        **changes,
    }


def wait_for_sweep(client, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sweep = client.get("/api/status").json()["sweep"]
        if not sweep["active"]:
            return sweep
        time.sleep(0.1)
    raise AssertionError("sweep did not finish")


def test_sweep_runs_every_combination_and_locks_the_controls(client):
    client.post("/api/prior", json={"distance_m": 2.0})
    started = client.post("/api/experiments/sweep", json=sweep_request())
    assert started.status_code == 200
    assert started.json()["total"] == 2
    assert client.post("/api/prior", json={"distance_m": 3.0}).status_code == 409
    assert client.post("/api/experiments/start", json={}).status_code == 409
    assert client.post("/api/experiments/sweep", json=sweep_request()).status_code == 409
    sweep = wait_for_sweep(client)
    assert sweep["outcome"] == "completed"
    assert [result["outcome"] for result in sweep["results"]] == ["completed", "completed"]
    batches = [client.get(f"/api/experiments/{r['batch_id']}").json() for r in sweep["results"]]
    assert [batch["sweep"]["index"] for batch in batches] == [1, 2]
    assert batches[0]["config"]["name"].startswith("Sweep [1/2] ch5 pre128")
    assert client.post("/api/prior", json={"distance_m": 3.0}).status_code == 200


def test_sweep_can_be_stopped_between_combinations(client):
    client.post("/api/prior", json={"distance_m": 2.0})
    batch = {"name": "Sweep", "duration_s": 30, "run_count": 1}
    assert client.post("/api/experiments/sweep", json=sweep_request(batch=batch)).status_code == 200
    assert client.post("/api/experiments/stop").status_code == 200
    sweep = wait_for_sweep(client)
    assert sweep["outcome"] == "stopped"
    assert len(sweep["results"]) <= 1


def test_sweep_requires_a_prior_and_valid_settings(client):
    assert client.post("/api/experiments/sweep", json=sweep_request()).status_code == 409
    assert client.post("/api/experiments/sweep", json=sweep_request(channel=[])).status_code == 422
    assert client.post("/api/experiments/sweep", json=sweep_request(preamble=[100])).status_code == 422
