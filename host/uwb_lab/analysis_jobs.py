from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
import uuid
from collections import OrderedDict
from importlib.metadata import version
from typing import Any

import numpy as np

from .analysis import (
    METHODS,
    AnalysisRequest,
    AnalysisSample,
    Metric,
    describe,
    direction_metrics,
    distribution_fit,
    pooled_power_spectrum,
)
from .core import utc_now, write_json_atomic
from .experiments import BatchRunner, sample_yield_pct
from .radio import _settle

logger = logging.getLogger(__name__)
ANALYSIS_VERSION = "noise-8"


class AnalysisService:
    def __init__(self, runner: BatchRunner) -> None:
        self.runner = runner
        self.jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.pending: tuple[str, dict[str, Any]] | None = None
        self.worker: asyncio.Task[None] | None = None
        self.current_job: str | None = None
        self.closing = False
        self.last_refresh: tuple[str, str, float] | None = None

    def submit(self, request: AnalysisRequest) -> dict[str, Any]:
        if self.closing:
            raise ValueError("Analysis service is shutting down")
        batch = self.runner.load_batch(request.batch_id)
        # run_from/run_to are 1-based run numbers (run-0007 is number 7), inclusive.
        all_runs = [run for run in batch["runs"] if run.get("session")]
        if request.exclude_runs:
            all_runs = [run for run in all_runs if run["run_id"] not in set(request.exclude_runs)]
        if request.run_from or request.run_to:
            first, last = request.run_from or 1, request.run_to or len(batch["runs"])
            numbered = {run["run_id"]: index + 1 for index, run in enumerate(batch["runs"])}
            all_runs = [run for run in all_runs if first <= numbered[run["run_id"]] <= last]
        runs = all_runs
        if request.scope == "run":
            runs = [run for run in runs if run["run_id"] == request.run_id]
        elif request.scope == "current":
            runs = runs[-1:]
        if not runs:
            raise ValueError("No recorded run matches this selection")
        # The spectrum always pools every recorded run of the batch, whatever the scope.
        spectrum_runs = all_runs if "psd" in request.methods else []
        involved = [run for run in all_runs if run in runs or run in spectrum_runs]
        if request.mode == "full" and any(run["state"] == "recording" for run in involved):
            raise ValueError("Full-data analysis requires closed runs")
        recipe = request.model_dump()
        key = hashlib.sha256(
            json.dumps(
                {
                    "recipe": recipe,
                    "runs": [(run["run_id"], run["state"]) for run in runs],
                    "spectrum_runs": [(run["run_id"], run["state"]) for run in spectrum_runs],
                    "batch_outcome": batch["outcome"],
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        if request.mode != "full" and self.last_refresh is not None:
            old_key, old_id, submitted = self.last_refresh
            if old_key == key and time.monotonic() - submitted < 2 and old_id in self.jobs:
                return self.jobs[old_id]
        directory = self.runner.batch_path(request.batch_id)
        sources = []
        for run in involved:
            path = (directory / run["session"] / "telemetry.ndjson").resolve()
            if not path.is_relative_to(directory.resolve()):
                raise ValueError("Recorded session path escapes the experiment")
            sources.append((run["run_id"], path, path.stat().st_size))
        job_id = uuid.uuid4().hex
        if self.pending:
            self.jobs[self.pending[0]]["state"] = "superseded"
        self.jobs[job_id] = {
            "job_id": job_id,
            "recipe_key": key,
            "recipe": recipe,
            "state": "queued",
            "created_at": utc_now(),
        }
        self.pending = (
            job_id,
            {
                "request": request,
                "batch": batch,
                "runs": runs,
                "spectrum_ids": {run["run_id"] for run in spectrum_runs},
                "directory": directory,
                "sources": sources,
            },
        )
        while len(self.jobs) > 8:
            candidate = next(
                (
                    identifier
                    for identifier, job in self.jobs.items()
                    if job["state"] not in ("queued", "running")
                ),
                None,
            )
            if candidate is None:
                break
            del self.jobs[candidate]
        if request.mode != "full":
            self.last_refresh = key, job_id, time.monotonic()
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._drain())
            self.worker.add_done_callback(self._worker_done)
        return self.jobs[job_id]

    def _worker_done(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error("Unexpected analysis worker failure", exc_info=error)
            if self.current_job in self.jobs:
                self.jobs[self.current_job].update(state="failed", error=str(error))

    async def _drain(self) -> None:
        while self.pending is not None:
            identifier, snapshot = self.pending
            self.pending = None
            self.current_job = identifier
            job = self.jobs[identifier]
            job["state"] = "running"
            try:
                output = await asyncio.to_thread(self.compute, snapshot)
                if snapshot["request"].mode == "full":
                    destination = snapshot["directory"] / "analyses"
                    destination.mkdir(exist_ok=True)
                    await asyncio.to_thread(
                        write_json_atomic,
                        destination / f"{identifier}.json",
                        {"job_id": identifier, "recipe": job["recipe"], "output": output},
                    )
                job.update(state="succeeded", output=output)
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RuntimeError) as error:
                logger.exception("Analysis failed for job %s", identifier)
                job.update(state="failed", error=str(error))
            job["finished_at"] = utc_now()
        self.current_job = None

    def get(self, job_id: str) -> dict[str, Any]:
        return self.jobs[job_id]

    async def close(self) -> None:
        self.closing = True
        if self.worker is not None:
            _, cancelled = await _settle(self.worker)
            if cancelled:
                raise asyncio.CancelledError

    def compute(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        request: AnalysisRequest = snapshot["request"]
        excluded = {"invalid": 0, "missing_prior": 0, "nonfinite": 0}
        digest = hashlib.sha256()
        revisions: set[int] = set()
        collected: list[tuple[str, AnalysisSample]] = []
        spectrum_samples: list[tuple[str, AnalysisSample]] = []
        scoped_ids = {run["run_id"] for run in snapshot["runs"]}

        def collect(run_id: str, raw: dict[str, Any]) -> None:
            sample = AnalysisSample.model_validate(raw)
            in_scope = run_id in scoped_ids
            reason = None
            if not sample.valid:
                reason = "invalid"
            elif sample.expected_m is None:
                reason = "missing_prior"
            elif not all(
                math.isfinite(value) for value in (sample.raw_m, sample.corrected_m, sample.expected_m)
            ):
                reason = "nonfinite"
            if reason:
                if in_scope:
                    excluded[reason] += 1
                return
            if run_id in snapshot["spectrum_ids"]:
                spectrum_samples.append((run_id, sample))
            if in_scope:
                if sample.prior_revision is not None:
                    revisions.add(sample.prior_revision)
                collected.append((run_id, sample))

        for run_id, path, size in snapshot["sources"]:
            with path.open("rb") as stream:
                remaining = size
                while remaining:
                    line = stream.readline(remaining)
                    if not line.endswith(b"\n"):
                        raise ValueError(f"{run_id}: incomplete recorded telemetry at snapshot boundary")
                    remaining -= len(line)
                    digest.update(line)
                    collect(run_id, json.loads(line))
        grouped: dict[str, list[AnalysisSample]] = {}
        group_direction: dict[str, str | None] = {}
        segment: dict[str, tuple[int, tuple[int, float | None] | None]] = {}
        for run_id, sample in spectrum_samples:
            # A direction swap changes the initiator, whose clock and counter are unrelated to the other's.
            # A new expected distance (the setup moved) shifts the bias, so the residuals are not comparable
            # across it: each stretch is centred and correlated on its own.
            index, previous = segment.get(run_id, (0, None))
            state = (sample.board, sample.expected_m)
            if previous is not None and previous != state:
                index += 1
            segment[run_id] = (index, state)
            key = run_id if index == 0 else f"{run_id}~{index}"
            grouped.setdefault(key, []).append(sample)
            group_direction[key] = sample.direction

        def arrays(samples: list[AnalysisSample]):
            return (
                np.array(
                    [getattr(sample, request.field) - sample.expected_m for sample in samples],
                    dtype=np.float64,
                ),
                np.array([sample.time_ms for sample in samples], dtype=np.int64),
                np.array([sample.seq for sample in samples], dtype=np.int64),
            )

        values, _, _ = arrays([sample for _, sample in collected])
        by_direction: dict[str, list[AnalysisSample]] = {}
        for _, sample in collected:
            if sample.direction:
                by_direction.setdefault(sample.direction, []).append(sample)
        directions = [name for name in ("forward", "reverse") if len(by_direction.get(name, [])) > 1]
        split = request.split_directions and len(directions) == 2
        results = []

        def emit(method: str, result, direction: str | None = None) -> None:
            label = METHODS[method]["label"]
            results.append(
                {
                    "method": method,
                    "label": f"{label} ({direction})" if direction else label,
                    "direction": direction,
                    "run_id": None,
                    "result": result.model_dump(mode="json"),
                }
            )

        for method in dict.fromkeys(request.methods):
            if method == "statistics":
                result = describe(values)
                yield_pct = sample_yield_pct(snapshot["batch"], snapshot["runs"])
                result.metrics.extend(
                    direction_metrics({name: arrays(items)[0] for name, items in by_direction.items()})
                )
                if yield_pct is not None and result.metrics:
                    result.metrics.append(
                        Metric(key="sample_yield_pct", label="Sample yield", value=yield_pct, unit="%")
                    )
                emit(method, result)
            elif method == "distribution":
                for name in directions if split else [None]:
                    subset = arrays(by_direction[name])[0] if name else values
                    emit(
                        method,
                        distribution_fit(
                            subset, request.histogram_bins, request.fit, request.components, request.seed
                        ),
                        name,
                    )
            else:
                for name in directions if split else [None]:
                    runs = [
                        (run_id, *arrays(samples))
                        for run_id, samples in grouped.items()
                        if name is None or group_direction[run_id] == name
                    ]
                    emit(method, pooled_power_spectrum(runs, request.acf_highpass), name)
        return {
            "included_count": len(collected),
            "excluded": excluded,
            "results": results,
            "mode": request.mode,
            "provenance": {
                "batch_id": request.batch_id,
                "batch_outcome": snapshot["batch"]["outcome"],
                "runs": [{"run_id": run["run_id"], "state": run["state"]} for run in snapshot["runs"]],
                "spectrum_runs": sorted(snapshot["spectrum_ids"]),
                "source_sha256": digest.hexdigest(),
                "prior_revisions": sorted(revisions),
                "field": request.field,
                "analysis_version": ANALYSIS_VERSION,
                "created_at": utc_now(),
                "libraries": {name: version(name) for name in ("numpy", "scipy", "scikit-learn")},
            },
        }
