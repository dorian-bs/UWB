from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from .core import derive_diagnostics
from .experiments import sample_yield_pct
from .radio import TX_POWER_PRESETS

FACTORS = {
    "channel": "Channel",
    "preamble": "Preamble",
    "data_rate": "Data rate",
    "tx_power_db": "TX power",
    "rate_hz": "Ranging rate",
}

# kind "log": positive and multiplicative, so averaged and compared as ratios; "linear": differences.
# better: which direction wins when ranking ("low", "high", "zero" = closest to zero, None = no winner).
METRICS = [
    {"key": "sigma_1s_mm", "label": "1 s precision", "unit": "mm", "kind": "log", "better": "low",
     "hint": "Noise left after averaging one second of ranging: within-run σ × √(τ / observed rate). "
             "Puts slow and fast ranging rates on one scale; run-to-run scatter and bias are not included."},
    {"key": "sigma_mm", "label": "σ within run", "unit": "mm", "kind": "log", "better": "low",
     "hint": "Standard deviation of the residual inside a run (each run, or stretch between direction swaps, "
             "centred on its own mean). The noise a single reading carries."},
    {"key": "rmse_mm", "label": "RMSE", "unit": "mm", "kind": "log", "better": "low",
     "hint": "Root-mean-square residual against the prior: bias and noise together."},
    {"key": "bias_mm", "label": "Bias", "unit": "mm", "kind": "linear", "better": "zero",
     "hint": "Mean residual against the prior (signed); comparable only at the same expected distance."},
    {"key": "yield_pct", "label": "Yield", "unit": "%", "kind": "linear", "better": "high",
     "hint": "Recorded samples over the samples expected at the configured rate."},
    {"key": "rx_power_dbm", "label": "RX power", "unit": "dBm", "kind": "linear", "better": None,
     "hint": "Mean received signal power, gain-step corrected: the link budget the setting leaves. "
             "Needs record v4; blank for earlier recordings."},
]  # fmt: skip
METRIC_KIND = {metric["key"]: metric["kind"] for metric in METRICS}

MIN_TAU_SAMPLES = 20  # shorter stretches count as white
OUTLIER_SIGMAS = 5.0
LABEL = re.compile(r"ch(\d+) pre(\d+) (6\.8M|\d+k) (-?\d+)dB ([\d.]+)Hz$")

_cache: dict[tuple, dict[str, Any]] = {}


def sweep_name(batch: dict[str, Any]) -> str:
    return re.sub(r" \[\d+/\d+\] .*$", "", batch["config"]["name"])


def list_sweeps(batches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per sweep, newest first; `batches` may hold every archived batch."""
    sweeps: dict[str, dict[str, Any]] = {}
    for batch in batches:
        info = batch.get("sweep")
        if not info:
            continue
        entry = sweeps.setdefault(
            info["sweep_id"],
            {
                "sweep_id": info["sweep_id"],
                "name": sweep_name(batch),
                "started_at": batch.get("started_at"),
                "planned": info["total"],
                "recorded": 0,
            },
        )
        entry["recorded"] += 1
        entry["started_at"] = min(entry["started_at"] or "", batch.get("started_at") or "") or None
    return sorted(sweeps.values(), key=lambda entry: entry["started_at"] or "", reverse=True)


def batch_settings(batch: dict[str, Any]) -> dict[str, float | int | None]:
    """The radio settings a batch ran with: the TX board's snapshot, else the label in the batch name."""
    tx = (((batch.get("radio") or {}).get("boards") or {}).get("tx") or {}).get("state") or {}
    if "channel" in tx:
        preset = tx.get("tx_power")
        period = tx.get("period_ms")
        return {
            "channel": tx["channel"],
            "preamble": tx.get("preamble"),
            "data_rate": tx.get("data_rate"),
            "tx_power_db": TX_POWER_PRESETS.index(preset) * -3 if preset in TX_POWER_PRESETS else None,
            "rate_hz": round(1000 / period, 3) if period else None,
        }
    found = LABEL.search(batch["config"]["name"])
    if not found:
        return dict.fromkeys(FACTORS)
    channel, preamble, rate, power, hz = found.groups()
    return {
        "channel": int(channel),
        "preamble": int(preamble),
        "data_rate": 6800 if rate == "6.8M" else int(rate[:-1]),
        "tx_power_db": int(power),
        "rate_hz": float(hz),
    }


def level_label(key: str, value: float | int | None) -> str:
    if value is None:
        return "?"
    if key == "data_rate":
        return "6.8 Mbps" if value == 6800 else f"{value:g} kbps"
    if key == "tx_power_db":
        return f"{value:g} dB"
    if key == "rate_hz":
        return f"{value:g} Hz"
    return f"{value:g}"


def _read_run(path: Path, field: str) -> dict[str, Any]:
    """Residuals of the valid samples of one run, in stretches, plus the mean diagnostics.

    A stretch ends where the initiator or the expected distance changes: their offsets are not comparable.
    A half-written last line (a run still being recorded) is skipped. The diagnostics are derived again from
    the raw fields: the derived values stored in recordings made before record v4 are wrong.
    """
    stretches: list[list[float]] = []
    diagnostics: dict[str, list[float]] = {"rx_power_dbm": [], "fp_gap_db": []}
    expected_values: set[float] = set()
    state = None
    with path.open("rb") as stream:
        for line in stream:
            try:
                sample = json.loads(line)
            except ValueError:
                continue
            expected, value = sample.get("expected_m"), sample.get(field)
            if not sample.get("valid") or not all(
                isinstance(number, (int, float)) and math.isfinite(number) for number in (expected, value)
            ):
                continue
            key = (sample.get("board"), expected)
            if key != state:
                stretches.append([])
                state = key
            stretches[-1].append(value - expected)
            expected_values.add(expected)
            try:
                derived = derive_diagnostics(sample)
            except (KeyError, TypeError):  # record v1 carries no diagnostics
                continue
            for name, values in diagnostics.items():
                reading = derived.get(name)
                if reading is not None and math.isfinite(reading):
                    values.append(reading)
    return {"stretches": stretches, "diagnostics": diagnostics, "expected": expected_values}


def effective_samples(values: np.ndarray, max_lag: int = 200) -> float:
    """n / tau, tau from Geyer's initial positive sequence (as in notebooks/uwbnoise)."""
    n = len(values)
    if n < MIN_TAU_SAMPLES:
        return float(n)
    centred = values - values.mean()
    spectrum = np.fft.rfft(centred, 2 * n)
    autocovariance = np.fft.irfft(spectrum * np.conj(spectrum))[: min(max_lag, n - 1) + 1]
    if autocovariance[0] <= 0:
        return float(n)
    rho = autocovariance / autocovariance[0]
    pairs = rho[: len(rho) // 2 * 2 : 2] + rho[1 : len(rho) // 2 * 2 : 2]
    total = 0.0
    for pair in pairs:
        if pair <= 0:
            break
        total += pair
    return float(n / max(-1.0 + 2.0 * total, 1.0 / n))


def combination_metrics(runs: list[dict[str, Any]], duration_s: float) -> dict[str, Any]:
    """Noise metrics of one combination from its closed runs (see METRICS); None where undefined."""
    stretches = [np.asarray(part) for run in runs for part in run["stretches"] if len(part)]
    metrics: dict[str, Any] = {key: None for key in (
        "sigma_mm", "sigma_1s_mm", "robust_sigma_mm", "outlier_pct", "rmse_mm", "bias_mm", "run_scatter_mm",
        "lag1", "tau", "rate_hz_observed", "rel_se", "rx_power_dbm", "fp_gap_db",
    )}  # fmt: skip
    n = sum(len(part) for part in stretches)
    metrics["n"] = n
    if not n:
        return metrics
    everything = np.concatenate(stretches)
    metrics["bias_mm"] = 1e3 * float(everything.mean())
    metrics["rmse_mm"] = 1e3 * float(np.sqrt(np.mean(everything**2)))
    run_means = [
        np.concatenate([np.asarray(part) for part in run["stretches"]]).mean()
        for run in runs
        if sum(len(part) for part in run["stretches"]) >= 2
    ]
    if len(run_means) >= 2:
        metrics["run_scatter_mm"] = 1e3 * float(np.std(run_means, ddof=1))
    for name in ("rx_power_dbm", "fp_gap_db"):
        readings = [value for run in runs for value in run["diagnostics"][name]]
        metrics[name] = float(np.mean(readings)) if readings else None
    dof = n - len(stretches)
    if dof < 2:
        return metrics
    sigma = math.sqrt(sum(float(np.sum((part - part.mean()) ** 2)) for part in stretches) / dof)
    metrics["sigma_mm"] = 1e3 * sigma
    centred = np.concatenate([part - np.median(part) for part in stretches])
    robust = 1.4826 * float(np.median(np.abs(centred - np.median(centred))))
    metrics["robust_sigma_mm"] = 1e3 * robust
    if robust > 0:
        metrics["outlier_pct"] = 100 * float(np.mean(np.abs(centred) > OUTLIER_SIGMAS * robust))
    ess = sum(effective_samples(part) for part in stretches)
    metrics["tau"] = n / ess
    metrics["rel_se"] = 1 / math.sqrt(2 * max(ess, 1.0))
    # Lag-1 correlation of consecutive readings, within stretches.
    pairs = [(part[:-1], part[1:]) for part in stretches if len(part) > 2]
    if pairs:
        first = np.concatenate([a - a.mean() for a, _ in pairs])
        second = np.concatenate([b - b.mean() for _, b in pairs])
        scale = math.sqrt(float(np.sum(first**2) * np.sum(second**2)))
        metrics["lag1"] = float(np.sum(first * second)) / scale if scale > 0 else None
    if duration_s > 0:
        metrics["rate_hz_observed"] = n / duration_s
        metrics["sigma_1s_mm"] = 1e3 * sigma * math.sqrt(metrics["tau"] * duration_s / n)
    return metrics


def _effects(rows: list[dict[str, Any]], factors: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Main effect of every varying factor on every metric: the share of the variation between combinations
    it explains (between-level over total sum of squares) and the level means."""
    effects: dict[str, list[dict[str, Any]]] = {}
    for metric in METRICS:
        key, log = metric["key"], metric["kind"] == "log"
        points = [
            (row["settings"], math.log(row[key]) if log else row[key])
            for row in rows
            if row.get(key) is not None and (row[key] > 0 or not log)
        ]
        grand = float(np.mean([value for _, value in points])) if points else 0.0
        total = sum((value - grand) ** 2 for _, value in points)
        found = []
        for factor in factors:
            groups: dict[Any, list[float]] = {}
            for settings, value in points:
                if settings[factor] is not None:
                    groups.setdefault(settings[factor], []).append(value)
            if len(groups) < 2:
                continue
            means = {level: float(np.mean(values)) for level, values in groups.items()}
            between = sum(len(groups[level]) * (mean - grand) ** 2 for level, mean in means.items())
            shown = {level: math.exp(mean) if log else mean for level, mean in means.items()}
            low, high = min(shown.values()), max(shown.values())
            found.append(
                {
                    "factor": factor,
                    "share": between / total if total > 0 else 0.0,
                    "span": high / low if log and low > 0 else high - low,
                    "levels": [
                        {"value": level, "label": level_label(factor, level), "mean": shown[level],
                         "count": len(groups[level])}
                        for level in sorted(shown)
                    ],
                }
            )  # fmt: skip
        effects[key] = sorted(found, key=lambda item: item["share"], reverse=True)
    return effects


def analyse_sweep(
    batches: list[dict[str, Any]],
    batch_directory: Callable[[str], Path],
    *,
    field: str = "corrected_m",
) -> dict[str, Any]:
    """Compare the combinations of one sweep: a row of metrics per batch, which settings vary and which
    of them moves each metric most."""
    batches = sorted(batches, key=lambda batch: batch["sweep"]["index"])
    rows, expected_distances = [], set()
    for batch in batches:
        directory = batch_directory(batch["batch_id"])
        closed = [run for run in batch["runs"] if run.get("session") and run["state"] != "recording"]
        paths = [directory / run["session"] / "telemetry.ndjson" for run in closed]
        stamps = tuple((path.stat().st_size, path.stat().st_mtime_ns) for path in paths)
        signature = (directory, field, tuple((run["run_id"], run["state"]) for run in closed), stamps)
        if signature not in _cache:
            loaded = [_read_run(path, field) for path in paths]
            duration = sum(run.get("duration_s") or 0 for run in closed)
            _cache[signature] = {
                **combination_metrics(loaded, duration),
                "runs": len(closed),
                "duration_s": duration,
                "expected_m": sorted(set().union(*(run["expected"] for run in loaded))),
                "yield_pct": sample_yield_pct(batch, closed) if closed else None,
            }
        measured = _cache[signature]
        expected_distances.update(measured["expected_m"])
        settings = batch_settings(batch)
        rows.append(
            {
                "batch_id": batch["batch_id"],
                "index": batch["sweep"]["index"],
                "label": re.sub(r"^.*\[\d+/\d+\] ", "", batch["config"]["name"]),
                "outcome": batch["outcome"],
                "reason": batch.get("error")
                or next((run.get("reason") for run in batch["runs"] if run.get("reason")), None),
                "settings": settings,
                **{key: value for key, value in measured.items() if key != "expected_m"},
            }
        )
    varying = [
        key
        for key in FACTORS
        if len({row["settings"][key] for row in rows if row["settings"][key] is not None}) > 1
    ]
    fixed = []
    for key in FACTORS:
        levels = {row["settings"][key] for row in rows} - {None}
        if len(levels) == 1 and key not in varying:
            fixed.append({"key": key, "title": FACTORS[key], "label": level_label(key, levels.pop())})
    with_data = [row for row in rows if row["sigma_mm"] is not None]
    warnings = []
    if len(expected_distances) > 1:
        distances = ", ".join(f"{value:g} m" for value in sorted(expected_distances))
        warnings.append(
            f"Expected distance differs between combinations ({distances}): bias and RMSE are not comparable."
        )
    missing = [row["label"] for row in rows if row["n"] == 0]
    if missing:
        warnings.append(f"No usable measurements: {', '.join(missing)}.")
    planned = batches[0]["sweep"]["total"] if batches else 0
    if len(rows) < planned:
        warnings.append(f"{len(rows)} of {planned} combinations recorded so far.")
    return {
        "sweep_id": batches[0]["sweep"]["sweep_id"] if batches else None,
        "name": sweep_name(batches[0]) if batches else "",
        "field": field,
        "planned": planned,
        "recorded": len(rows),
        "with_data": len(with_data),
        "metrics": METRICS,
        "fixed": fixed,
        "factors": [
            {
                "key": key,
                "title": FACTORS[key],
                "levels": [
                    {"value": level, "label": level_label(key, level)}
                    for level in sorted({row["settings"][key] for row in rows} - {None})
                ],
            }
            for key in varying
        ],
        "combinations": rows,
        "effects": _effects(with_data, varying),
        "warnings": warnings,
    }
