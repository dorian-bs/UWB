from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TextIO

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .analysis import Moments
from .core import Prior, SessionRecorder, utc_now, write_json_atomic
from .radio import TX_POWER_PRESETS, ControlError, RadioConfig

logger = logging.getLogger(__name__)


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(default="experiment", max_length=80)
    notes: str = Field(default="", max_length=200)
    duration_s: float = Field(default=300, gt=0)
    run_count: int = Field(default=3, ge=1, strict=True)
    interval_s: float = Field(default=10, ge=0)
    start_delay_s: float = Field(default=0, ge=0)
    manual_start: bool = False
    # Direction plan. -1: stay in one direction. 0: alternate direction between runs (the 2nd, 4th, ... run
    # goes the opposite way to the 1st). Odd n: swap initiator and responder n times inside each run, at
    # equal spacing, so every run holds both directions. The run splits into n + 1 equal segments; an odd
    # n makes that even, so each direction gets the same number of segments (and measurement time).
    swaps_per_run: int = Field(default=-1, ge=-1, strict=True)

    @model_validator(mode="after")
    def _check_swaps(self) -> BatchInput:
        if self.swaps_per_run > 0:
            if self.swaps_per_run % 2 == 0:
                raise ValueError(
                    "swaps_per_run must be -1, 0 or odd so both directions get equal measurement time"
                )
            if self.duration_s / (self.swaps_per_run + 1) < MIN_SEGMENT_S:
                raise ValueError(f"swaps_per_run leaves less than {MIN_SEGMENT_S:g} s between swaps")
        return self


MIN_SEGMENT_S = 5.0  # shortest allowed time between in-run swaps
OPPOSITE = {"forward": "reverse", "reverse": "forward"}
FIELDS = ("raw_m", "corrected_m")


def run_sample_yield(batch: dict[str, Any], run: dict[str, Any]) -> tuple[int, float] | None:
    """Samples recorded and samples expected at the rate the TX board was configured for."""
    tx = ((batch.get("radio") or {}).get("boards") or {}).get("tx") or {}
    period_ms = (tx.get("state") or {}).get("period_ms")
    duration_s = run.get("duration_s")
    if not period_ms or not duration_s or "sample_count" not in run:
        return None
    return run["sample_count"], duration_s * 1000 / period_ms


def sample_yield_pct(batch: dict[str, Any], runs: list[dict[str, Any]]) -> float | None:
    parts = [part for run in runs if (part := run_sample_yield(batch, run))]
    expected = sum(part[1] for part in parts)
    return 100 * sum(part[0] for part in parts) / expected if expected else None


class BatchRunner:
    def __init__(
        self,
        root: Path,
        recorder: SessionRecorder,
        *,
        clock: Callable[[], float] = time.monotonic,
        health_snapshot: Callable[[], dict[str, int]] = dict,
        direction: Callable[[], str] | None = None,
        swap: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        self.direction = direction
        self.swap = swap
        self.segment_started = 0.0
        self.direction_moments: dict[str, dict[str, Moments]] = {}
        self.root = root / "experiments"
        self.recorder = recorder
        self.clock = clock
        self.health_snapshot = health_snapshot
        self.active = False
        self.meta: dict[str, Any] | None = None
        self.directory: Path | None = None
        self.intervals: TextIO | None = None
        self.phase = "idle"
        self.index = 0
        self.deadline = 0.0
        self.phase_started = 0.0
        self.pending_stop: tuple[str, str] | None = None
        self.moments = {field: Moments() for field in ("raw_m", "corrected_m")}
        self.prior: Prior | None = None

    def _persist(self) -> None:
        if self.directory is not None:
            write_json_atomic(self.directory / "manifest.json", self.meta)

    def _unique_name(self, name: str) -> str:
        used = set()
        for manifest in self.root.glob("*/manifest.json"):
            try:
                used.add(json.loads(manifest.read_text(encoding="utf-8"))["config"]["name"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
        if name not in used:
            return name
        number = 2
        while f"{name} {number}"[-80:] in used:
            number += 1
        return f"{name} {number}"[-80:]

    def start(
        self,
        payload: BatchInput,
        *,
        source: str,
        prior: Prior,
        radio_snapshot: dict[str, Any] | None,
        sweep: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.active or self.recorder.active:
            raise ValueError("Another batch or recording is active")
        payload = payload.model_copy(update={"name": self._unique_name(payload.name)})
        self.directory = self.root / uuid.uuid4().hex
        self.directory.mkdir(parents=True)
        self.prior = prior
        self.meta = {
            "format_version": 1,
            "batch_id": self.directory.name,
            "config": payload.model_dump(),
            "source": source,
            "prior": prior.to_dict(),
            "radio": radio_snapshot,
            "started_at": utc_now(),
            "start_direction": self.direction() if self.direction else None,
            "outcome": "running",
            "error": None,
            **({"sweep": sweep} if sweep else {}),
            "runs": [
                {"run_id": f"run-{index + 1:04d}", "state": "planned", "session": None}
                for index in range(payload.run_count)
            ],
        }
        self.index = 0
        self.pending_stop = None
        self.active = True
        try:
            self.intervals = (self.directory / "intervals.ndjson").open("a", encoding="utf-8")
            self._persist()
            self._begin_run()
        except OSError as error:
            self.stop("failed", f"Recording startup failed: {error}")
            raise
        return self.status()

    def _begin_run(self) -> None:
        """Enter the waiting phase (manual mode), the start-delay countdown, or record immediately."""
        assert self.meta is not None
        config = self.meta["config"]
        self.phase_started = self.clock()
        if config["manual_start"]:
            self.phase = "waiting"
            self.deadline = self.phase_started
            self._persist()
        elif config["start_delay_s"] > 0:
            self.phase = "delay"
            self.deadline = self.phase_started + config["start_delay_s"]
            self._persist()
        else:
            self._start_recording()

    def _target_direction(self) -> str | None:
        assert self.meta is not None
        start = self.meta.get("start_direction")
        if start is None or self.meta["config"]["swaps_per_run"] != 0:
            return None
        return start if self.index % 2 == 0 else OPPOSITE[start]

    def _start_recording(self) -> None:
        """Open the run, first switching direction when this run must go the other way."""
        target = self._target_direction()
        if target is not None and self.direction is not None and self.direction() != target:
            self.phase = "swap"
            self.phase_started = self.clock()
            self.deadline = float("inf")
            self._persist()
        else:
            self._open_run()

    def begin_waiting_run(self) -> dict[str, Any]:
        if not self.active or self.phase != "waiting":
            raise ValueError("No run is waiting to be started")
        assert self.meta is not None
        if self.meta["config"]["start_delay_s"] > 0:
            self.phase_started = self.clock()
            self.phase = "delay"
            self.deadline = self.phase_started + self.meta["config"]["start_delay_s"]
            self._persist()
        else:
            self._start_recording()
        return self.status()

    def _open_run(self) -> None:
        assert self.meta is not None and self.directory is not None and self.prior is not None
        run = self.meta["runs"][self.index]
        path = self.recorder.start(run["run_id"], self.meta["source"], parent=self.directory / "runs")
        run.update(
            state="recording",
            direction=self.direction() if self.direction else None,
            swaps=0,
            session=str(path.relative_to(self.directory)),
            started_at=utc_now(),
            sample_count=0,
            excluded_count=0,
            health_start=self.health_snapshot(),
        )
        self.moments = {field: Moments() for field in FIELDS}
        self.direction_moments = {}
        self.phase = "recording"
        self.phase_started = self.segment_started = self.clock()
        self.recorder.record_prior(self.prior)
        if self.meta["radio"] is not None:
            self.recorder.record_radio(
                {
                    "event": "snapshot",
                    "host_time": utc_now(),
                    "boards": self.meta["radio"]["boards"],
                    "error": self.meta["radio"].get("last_error"),
                }
            )
        self.phase_started = self.clock()
        self.deadline = self.phase_started + self.meta["config"]["duration_s"]
        self._persist()

    def request_stop(self, outcome: str, reason: str) -> None:
        if self.active and self.pending_stop is None:
            self.pending_stop = (outcome, reason)

    def _close_run(self, state: str, reason: str | None = None) -> None:
        assert self.meta is not None
        run = self.meta["runs"][self.index]
        run.update(
            ended_at=utc_now(),
            duration_s=max(0, self.clock() - self.phase_started),
            summaries={field: moments.summary() for field, moments in self.moments.items()},
            summary=self.moments["corrected_m"].summary(),
        )
        self._direction_summaries(run)
        run["sample_yield_pct"] = sample_yield_pct(self.meta, [run])
        end = self.health_snapshot()
        run["health_delta"] = {
            key: end[key] - value if end.get(key, value) >= value else None
            for key, value in run.get("health_start", {}).items()
            if key in end
        }
        try:
            if self.recorder.active:
                self.recorder.stop(completed=state == "completed", reason=reason)
        except OSError as error:
            run.update(state="failed", reason=f"Session finalization failed: {error}")
            raise
        run.update(state=state, reason=reason)

    def advance(self) -> None:
        if not self.active:
            return
        if self.pending_stop is not None:
            self.stop(*self.pending_stop)
            return
        if self.phase in ("waiting", "swap") or self.clock() < self.deadline:
            return
        assert self.meta is not None
        if self.phase == "delay":
            self._start_recording()
        elif self.phase == "recording":
            if not self.moments["corrected_m"].count:
                self.stop("failed", "No valid measurements in the run")
                return
            self._close_run("completed")
            if self.index + 1 == len(self.meta["runs"]):
                self.stop("completed", None)
                return
            self.phase_started = self.clock()
            if self.meta["config"]["manual_start"]:
                self.index += 1
                self.phase = "waiting"
                self.deadline = self.phase_started
            else:
                self.phase = "interval"
                self.deadline = self.phase_started + self.meta["config"]["interval_s"]
            self._persist()
            self.advance()
        elif self.phase == "interval":
            self.index += 1
            self.phase = "idle"
            self._begin_run()

    def record_cir(self, window: dict[str, Any]) -> None:
        """CIR windows belong to the run being recorded; those between runs are dropped."""
        if self.active and self.phase == "recording":
            self.recorder.record_cir(window)

    def record_sample(self, sample: dict[str, Any]) -> str | None:
        self.advance()
        if not self.active:
            return None
        assert self.meta is not None
        if self.phase != "recording":
            assert self.intervals is not None
            run_key = "after_run" if self.phase == "interval" else "before_run"
            self.intervals.write(
                json.dumps(
                    {"phase": self.phase, run_key: self.meta["runs"][self.index]["run_id"], "sample": sample},
                    allow_nan=False,
                )
                + "\n"
            )
            self.intervals.flush()
            return None
        self.recorder.record_sample(sample)
        run = self.meta["runs"][self.index]
        run["sample_count"] += 1
        expected = sample.get("expected_m")
        if sample["valid"] and isinstance(expected, (int, float)) and math.isfinite(expected):
            for field, moments in self.moments.items():
                moments.add(sample[field] - expected)
        else:
            run["excluded_count"] += 1
        run["summary"] = self.moments["corrected_m"].summary()
        run["summaries"] = {field: moments.summary() for field, moments in self.moments.items()}
        direction = sample.get("direction")
        if direction and sample["valid"] and isinstance(expected, (int, float)) and math.isfinite(expected):
            moments = self.direction_moments.setdefault(direction, {field: Moments() for field in FIELDS})
            for field, value in moments.items():
                value.add(sample[field] - expected)
            self._direction_summaries(run)
        return run["run_id"]

    def _direction_summaries(self, run: dict[str, Any]) -> None:
        """Residual statistics per direction, and the offset between them (zero when symmetric)."""
        if not self.direction_moments:
            return
        summaries = {
            direction: {field: moments.summary() for field, moments in fields.items()}
            for direction, fields in self.direction_moments.items()
        }
        run["direction_summaries"] = summaries
        forward, reverse = summaries.get("forward"), summaries.get("reverse")
        if forward and reverse and forward["corrected_m"]["count"] and reverse["corrected_m"]["count"]:
            run["direction_offset_m"] = forward["corrected_m"]["bias_m"] - reverse["corrected_m"]["bias_m"]
            run["direction_mean_m"] = (
                forward["corrected_m"]["bias_m"] + reverse["corrected_m"]["bias_m"]
            ) / 2

    def stop(self, outcome: str, reason: str | None) -> None:
        if not self.active:
            return
        assert self.meta is not None
        errors = []
        try:
            if self.phase == "recording" and self.meta["runs"][self.index]["state"] == "recording":
                try:
                    self._close_run("failed" if outcome == "failed" else "incomplete", reason)
                except OSError as error:
                    errors.append(str(error))
            if self.intervals is not None:
                try:
                    self.intervals.close()
                except OSError as error:
                    errors.append(str(error))
            for run in self.meta["runs"]:
                if run["state"] == "planned":
                    run["state"] = "not_executed"
            self.meta.update(
                outcome="failed" if errors else outcome,
                error="; ".join(errors) if errors else reason,
                ended_at=utc_now(),
            )
            try:
                self._persist()
            except OSError as error:
                errors.append(str(error))
                self.meta.update(outcome="failed", error="; ".join(errors))
            if errors:
                raise OSError(f"Batch finalization failed: {'; '.join(errors)}")
        finally:
            self.active = False
            self.phase = "idle"
            self.intervals = None
            self.pending_stop = None

    async def _change_direction(self) -> None:
        if self.swap is None or not self.active or self.meta is None:
            return
        config = self.meta["config"]
        run = self.meta["runs"][self.index]
        phase = self.phase
        if phase == "swap":
            starting = True
        elif (
            phase == "recording"
            and run["swaps"] < config["swaps_per_run"]
            and self.clock() - self.phase_started
            >= (run["swaps"] + 1) * config["duration_s"] / (config["swaps_per_run"] + 1)
        ):
            starting = False
        else:
            return
        try:
            await self.swap()
        except ControlError as error:
            if self.active and self.phase == phase:
                self.stop("failed", f"Direction swap failed: {error}")
            return
        if not self.active or self.phase != phase:
            return
        if starting:
            self._open_run()
        else:
            run["swaps"] += 1
            self.segment_started = self.clock()
            self._persist()

    async def supervise(self) -> None:
        while self.active:
            try:
                self.advance()
                await self._change_direction()
            except OSError as error:
                logger.exception("Experiment scheduling/storage failed")
                try:
                    self.stop("failed", str(error))
                except OSError:
                    logger.exception("Experiment finalization also failed; archive is incomplete")
            await asyncio.sleep(0.05)

    def status(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "batch_id": self.meta["batch_id"] if self.meta else None,
            "phase": self.phase,
            "outcome": self.meta["outcome"] if self.meta else None,
            "run_index": self.index + 1 if self.meta else 0,
            "run_id": self.meta["runs"][self.index]["run_id"] if self.meta else None,
            "run_count": len(self.meta["runs"]) if self.meta else 0,
            "elapsed_s": max(0, self.clock() - self.phase_started) if self.active else 0,
            "remaining_s": max(0, self.deadline - self.clock()) if self.active else 0,
            "duration_s": self.meta["config"]["duration_s"] if self.meta else 0,
            "interval_s": self.meta["config"]["interval_s"] if self.meta else 0,
            "start_delay_s": self.meta["config"]["start_delay_s"] if self.meta else 0,
            "prior": self.meta["prior"] if self.meta else None,
            "error": self.meta["error"] if self.meta else None,
        }

    def batch_path(self, batch_id: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", batch_id):
            raise ValueError("Invalid experiment identity")
        path = self.root / batch_id
        if path.is_symlink():
            raise ValueError("Experiment directory must not be a symbolic link")
        return path

    def load_batch(self, batch_id: str) -> dict[str, Any]:
        if self.meta and batch_id == self.meta["batch_id"]:
            return json.loads(json.dumps(self.meta))
        value = json.loads((self.batch_path(batch_id) / "manifest.json").read_text(encoding="utf-8"))
        if value["outcome"] == "running":
            value.update(outcome="interrupted", error="Host stopped before batch finalization")
            for run in value["runs"]:
                if run["state"] == "recording":
                    run["state"] = "incomplete"
                elif run["state"] == "planned":
                    run["state"] = "not_executed"
        for run in value["runs"]:
            if "sample_yield_pct" not in run:
                run["sample_yield_pct"] = sample_yield_pct(value, [run])
        return value

    def list_batches(self) -> list[dict[str, Any]]:
        if not self.root.exists():
            return []
        # Batch directories are random UUIDs, so order by start time (newest first).
        batches = [self.load_batch(path.parent.name) for path in self.root.glob("*/manifest.json")]
        return sorted(
            batches, key=lambda batch: (batch.get("started_at") or "", batch["batch_id"]), reverse=True
        )


MAX_SWEEP_COMBINATIONS = 200
SWEEP_POLL_S = 0.25


class SweepInput(BaseModel):
    """Every combination of the listed radio settings runs as one batch, back to back.

    Run length, run count, interval and the other timing fields come from `batch`; its name is the prefix
    of every batch name.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    batch: BatchInput = Field(default_factory=BatchInput)
    channel: list[int] = Field(min_length=1)
    preamble: list[int] = Field(min_length=1)
    data_rate: list[int] = Field(min_length=1)
    tx_power: list[int] = Field(min_length=1)
    sampling_hz: list[float] = Field(min_length=1)
    jitter_ms: int = Field(default=0, ge=0, strict=True)
    shuffle: bool = False

    @model_validator(mode="after")
    def _check_batch(self) -> SweepInput:
        if self.batch.manual_start:
            raise ValueError("A sweep cannot wait for a manual start before every run")
        return self


def combination_label(config: RadioConfig) -> str:
    power = TX_POWER_PRESETS.index(config.tx_power) * -3
    rate = "6.8M" if config.data_rate == 6800 else f"{config.data_rate}k"
    return f"ch{config.channel} pre{config.preamble} {rate} {power}dB {config.sampling_hz:g}Hz"


def sweep_plan(payload: SweepInput) -> list[RadioConfig]:
    """The validated radio configurations of a sweep, duplicates removed, in run order."""
    axes = [
        list(dict.fromkeys(values))
        for values in (
            payload.channel,
            payload.preamble,
            payload.data_rate,
            payload.tx_power,
            payload.sampling_hz,
        )
    ]
    total = math.prod(len(values) for values in axes)
    if total > MAX_SWEEP_COMBINATIONS:
        raise ValueError(f"{total} combinations; a sweep is limited to {MAX_SWEEP_COMBINATIONS}")
    plan = [
        RadioConfig(
            channel=channel,
            preamble=preamble,
            data_rate=data_rate,
            tx_power=tx_power,
            sampling_hz=sampling_hz,
            jitter_ms=payload.jitter_ms,
        )
        for channel, preamble, data_rate, tx_power, sampling_hz in itertools.product(*axes)
    ]
    if payload.shuffle:
        random.shuffle(plan)
    return plan


class SweepRunner:
    """Runs one batch per radio configuration, applying each configuration first."""

    def __init__(
        self,
        batches: BatchRunner,
        *,
        apply_radio: Callable[[RadioConfig], Awaitable[Any]],
        start_batch: Callable[[BatchInput, dict[str, Any]], Awaitable[Any]],
    ) -> None:
        self.batches = batches
        self.apply_radio = apply_radio
        self.start_batch = start_batch
        self.active = False
        self.task: asyncio.Task[None] | None = None
        self.sweep_id: str | None = None
        self.name = ""
        self.labels: list[str] = []
        self.results: list[dict[str, Any]] = []
        self.step = "idle"
        self.outcome: str | None = None
        self.error: str | None = None
        self.stop_requested = False

    def start(self, payload: SweepInput, plan: list[RadioConfig]) -> dict[str, Any]:
        if self.active:
            raise ValueError("A sweep is already running")
        self.sweep_id = uuid.uuid4().hex
        self.name = payload.batch.name
        self.labels = [combination_label(config) for config in plan]
        self.results = []
        self.outcome = self.error = None
        self.stop_requested = False
        self.active = True
        self.step = "radio"
        self.task = asyncio.create_task(self._run(payload, plan))
        return self.status()

    def request_stop(self) -> None:
        if self.active:
            self.stop_requested = True

    async def _run(self, payload: SweepInput, plan: list[RadioConfig]) -> None:
        outcome, error = "completed", None
        try:
            for index, config in enumerate(plan):
                if self.stop_requested:
                    outcome = "stopped"
                    break
                self.step = "radio"
                await self.apply_radio(config)
                if self.stop_requested:
                    outcome = "stopped"
                    break
                self.step = "batch"
                prefix = f"[{index + 1}/{len(plan)}] {self.labels[index]}"
                name = f"{payload.batch.name[: 80 - len(prefix) - 1]} {prefix}"
                info = {"sweep_id": self.sweep_id, "index": index + 1, "total": len(plan)}
                status = await self.start_batch(payload.batch.model_copy(update={"name": name}), info)
                while self.batches.active:
                    await asyncio.sleep(SWEEP_POLL_S)
                batch = self.batches.meta or {}
                result = {"batch_id": status["batch_id"], **{k: batch.get(k) for k in ("outcome", "error")}}
                self.results.append(result)
                # A combination that yields nothing (for example too weak a signal) must not end the sweep.
                if batch.get("outcome") in ("stopped", "interrupted"):
                    outcome, error = batch["outcome"], batch.get("error")
                    break
        except asyncio.CancelledError:
            outcome, error = "interrupted", "Host shutdown"
            raise
        except Exception as exc:  # a background task must report, not die silently
            logger.exception("Sweep failed")
            outcome, error = "failed", getattr(exc, "detail", None) or str(exc)
        finally:
            self.outcome, self.error = outcome, error
            self.active = False
            self.step = "idle"

    def status(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "sweep_id": self.sweep_id,
            "name": self.name,
            "step": self.step,
            "outcome": self.outcome,
            "error": self.error,
            "total": len(self.labels),
            "labels": self.labels,
            "results": self.results,
        }
