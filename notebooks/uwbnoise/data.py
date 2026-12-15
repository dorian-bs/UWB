"""Load recorded experiment batches into pandas (read-only, hardware-free).

Hierarchy used everywhere: batch (one experiment form, one prior) > run (independently restarted
capture) > segment (a stretch of one direction inside a run; runs with in-run swaps have several) >
sample (one DS-TWR exchange). Raw data is never modified: ``err_m = raw_m - distance_m`` and every
other derived column is added next to the recorded fields.

Only batches directly under ``data/sessions/experiments/`` are read; ``archives/`` is skipped.

Conditions that the host does not record structurally come from three places, later ones winning:

1. defaults (and the rig in use on the batch date, see ``RIGS``),
2. ``key=value`` tags typed into the batch *name or notes* field of the dashboard, e.g.
   ``d=1.500 tx_yaw=90 obstacle=wood mount=3`` (unknown keys become new columns),
3. ``notebooks/conditions.csv``, seeded once per batch with the resolved values and never overwritten,
   so it is the place to fix a label after the fact.
"""

from __future__ import annotations

import json
import os
import pickle
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import physics

ROOT = Path(__file__).resolve().parents[2]
# Overridable for dry runs on a copy of the data (UWB_EXPERIMENTS, UWB_CONDITIONS_CSV).
EXPERIMENTS = Path(os.environ.get("UWB_EXPERIMENTS", ROOT / "data" / "sessions" / "experiments"))
CONDITIONS_CSV = Path(os.environ.get("UWB_CONDITIONS_CSV", ROOT / "notebooks" / "conditions.csv"))
CACHE_DIR = ROOT / "notebooks" / ".cache"

# Positioning rig in use from each date on (UTC). Add a row when the mechanical setup changes.
RIGS = [("2000-01-01", "rig1"), ("2026-11-30", "rig2")]

LABELS = {"rig": None, "env": "lab", "tx_yaw_deg": 0.0, "rx_yaw_deg": 0.0, "obstacle": "none"}
TAG_ALIASES = {
    "d": "true_distance_m",
    "distance": "true_distance_m",
    "tx_yaw": "tx_yaw_deg",
    "rx_yaw": "rx_yaw_deg",
    "obst": "obstacle",
}
CSV_COLUMNS = ["batch_id", "date", "name", "include", *LABELS, "true_distance_m", "comment"]
RADIO = ["channel", "preamble", "data_rate", "tx_power", "tx_power_db", "rate_hz", "jitter_ms"]
# Batch columns copied onto every sample (extra tag columns are added automatically).
SAMPLE_BATCH_COLUMNS = ["batch", "date", "distance_m", *LABELS, *RADIO, "swap_mode"]
# Derived from the raw fields below when a run is read (physics.receive_levels): the values stored in
# recordings made before record v4 were computed without the gain step and are never used.
DIAGNOSTICS = ["rx_level_db", "fp_level_db", "rx_power_dbm", "fp_power_dbm", "fp_gap_db"]
CIR = ["ipatov_power", "ipatov_f1", "ipatov_f2", "ipatov_f3", "ipatov_accum_count", "ipatov_dgc", "cia_diag1"]
TIMING = ["ra_dtu", "rb_dtu", "da_dtu", "db_dtu"]
# Record v3: diagnostics of the responder's POLL ("pl_") and FINAL ("fn_") receptions, die temperatures
# (initiator / responder) and the boot id; v4 adds the receiver gain step ("dgc") of every reception.
# All NaN / None for older recordings.
PEER_RAW = [
    f"{p}{n}" for p in ("pl_", "fn_") for n in ("fp_index", "accum", "power", "f1", "f2", "f3", "dgc")
]
PEER_DIAG = [f"{p}{n}" for p in ("pl_", "fn_") for n in DIAGNOSTICS]
TEMPS = ["temp_init_c", "temp_resp_c"]
_CACHE_VERSION = 4
BATCH_FIELDS = {
    "batch_id", "short", "name", "notes", "started_at", "date", "outcome", "source", "n_runs_planned",
    "n_runs", "run_duration_s", "swaps_per_run", "swap_mode", "prior_m", "prior_uncertainty_m", "period_ms",
    "folder", "comment", "distance_m", "batch", "include", "true_distance_m", *RADIO, *LABELS,
}  # fmt: skip


# ------------------------------------------------------------------------------------------ labels


def parse_tags(text: str) -> dict[str, object]:
    """``key=value`` tokens of a free-text field; numbers are converted, keys normalised via aliases."""
    tags: dict[str, object] = {}
    for key, value in re.findall(r"([A-Za-z_][\w]*)\s*=\s*([^\s,;]+)", text or ""):
        key = TAG_ALIASES.get(key.lower(), key.lower())
        try:
            tags[key] = float(value)
        except ValueError:
            tags[key] = value
    return tags


def legacy_labels(name: str) -> dict[str, object]:
    """Best-effort labels from the naming habits of the first campaigns ("tx + 90d", "toaster")."""
    n = name.lower()
    out: dict[str, object] = {}
    if m := re.search(r"tx\s*\+\s*(\d+)\s*d", n):
        out["tx_yaw_deg"] = float(m.group(1))
    if m := re.search(r"rx\s*\+\s*(\d+)\s*d", n):
        out["rx_yaw_deg"] = float(m.group(1))
    found = [
        lab for lab, pat in [("plastic", "plastique"), ("toaster", "toaster"), ("wood", "bois")] if pat in n
    ]
    if found:
        out["obstacle"] = "+".join(sorted(found))
    return out


def rig_on(when: pd.Timestamp) -> str:
    rig = RIGS[0][1]
    for start, name in RIGS:
        if when >= pd.Timestamp(start, tz="UTC"):
            rig = name
    return rig


# ----------------------------------------------------------------------------------------- batches


def _manifests(experiments: Path) -> list[tuple[Path, dict]]:
    out = []
    for p in sorted(experiments.glob("*/manifest.json")):
        if p.parent.name == "archives":
            continue
        out.append((p.parent, json.loads(p.read_text())))
    return out


def _board_states(m: dict) -> dict[int, dict]:
    boards = ((m.get("radio") or {}).get("boards")) or {}
    out = {}
    for side in ("tx", "rx"):
        state = (boards.get(side) or {}).get("state") or {}
        if "board" in state:
            out[int(state["board"])] = state
    return out


def _batch_row(folder: Path, m: dict) -> dict:
    cfg, prior = m.get("config") or {}, m.get("prior") or {}
    tx = (((m.get("radio") or {}).get("boards") or {}).get("tx") or {}).get("state") or {}
    boards = _board_states(m)
    started = pd.Timestamp(m.get("started_at") or m.get("ended_at") or "2000-01-01T00:00:00+00:00")
    swaps = cfg.get("swaps_per_run", -1)
    swaps = -1 if swaps is None else int(swaps)
    power = hex(tx["tx_power"]) if tx.get("tx_power") is not None else None
    completed = [r for r in m.get("runs", []) if r.get("state") == "completed" and r.get("session")]
    name = (cfg.get("name") or "").strip()
    return {
        "batch_id": m["batch_id"],
        "short": m["batch_id"][:8],
        "name": name,
        "notes": cfg.get("notes") or "",
        "started_at": started,
        "date": started.strftime("%Y-%m-%d"),
        "outcome": m.get("outcome"),
        "source": m.get("source"),
        "n_runs_planned": cfg.get("run_count"),
        "n_runs": len(completed),
        "run_duration_s": cfg.get("duration_s"),
        "swaps_per_run": swaps,
        "swap_mode": {-1: "off", 0: "alternate"}.get(swaps, f"in-run x{swaps}"),
        "prior_m": prior.get("expected_distance_m"),
        "prior_uncertainty_m": prior.get("uncertainty_m"),
        "channel": tx.get("channel"),
        "preamble": tx.get("preamble"),
        "data_rate": tx.get("data_rate"),
        "tx_power": power,
        "tx_power_db": physics.TX_POWER_DB.get(power, np.nan),
        "period_ms": tx.get("period_ms"),
        "rate_hz": round(1000.0 / tx["period_ms"], 3) if tx.get("period_ms") else np.nan,
        "jitter_ms": tx.get("jitter_ms", 0) or 0,
        **{f"ant_dly_b{b}": s.get("tx_ant_dly") for b, s in sorted(boards.items())},
        **{f"fw_b{b}": s.get("fw") for b, s in sorted(boards.items())},
        **{f"boot_b{b}": s.get("boot") for b, s in sorted(boards.items())},
        "folder": str(folder),
    }


def load_batches(
    experiments: Path = EXPERIMENTS, conditions_csv: Path | None = CONDITIONS_CSV, sync_csv: bool = True
) -> pd.DataFrame:
    """One row per batch: config, radio settings at batch start, resolved condition labels.

    ``distance_m`` is the ground truth used for errors: the ``true_distance_m`` label when set,
    otherwise the batch prior. ``batch`` is a unique human-readable label (name + id prefix).
    With ``sync_csv`` new batches are appended to the conditions CSV (existing rows are never touched).
    """
    rows = [_batch_row(folder, m) for folder, m in _manifests(experiments)]
    if not rows:
        raise FileNotFoundError(f"no experiment manifests under {experiments}")
    b = pd.DataFrame(rows).sort_values("started_at").reset_index(drop=True)

    resolved = []
    for r in b.itertuples():
        lab: dict[str, object] = {**LABELS, "rig": rig_on(r.started_at), "include": r.outcome == "completed"}
        lab.update(legacy_labels(r.name))
        lab.update(parse_tags(f"{r.name} {r.notes}"))
        resolved.append(lab)
    labels = pd.DataFrame(resolved, index=b.index)

    if conditions_csv is not None:
        csv = _read_csv(conditions_csv)
        if sync_csv:
            csv = _append_new(csv, b, labels, conditions_csv)
        over = csv.set_index("batch_id").reindex(b["batch_id"])
        over.index = b.index
        for col in [c for c in over.columns if c not in ("date", "name", "comment")]:
            given = over[col].notna() & (over[col].astype(str).str.strip() != "")
            if given.any():
                if col not in labels:
                    labels[col] = np.nan
                labels[col] = labels[col].astype(object)
                labels.loc[given, col] = over.loc[given, col]
        b["comment"] = over["comment"].astype(object).fillna("") if "comment" in over else ""

    for col in labels.columns:
        b[col] = labels[col]
    b["include"] = b["include"].map(_as_bool)
    for col in labels.columns:
        if col not in ("include", "rig", "env", "obstacle"):
            b[col] = _maybe_numeric(b[col])
    b["distance_m"] = b["true_distance_m"].fillna(b["prior_m"]) if "true_distance_m" in b else b["prior_m"]
    b["batch"] = b["name"] + " #" + b["short"].str[:4]
    return b


def _maybe_numeric(col: pd.Series) -> pd.Series:
    num = pd.to_numeric(col, errors="coerce")
    return num if num.notna().sum() == col.notna().sum() else col


def _as_bool(v: object) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y")
    return bool(v) if v is not None and not (isinstance(v, float) and np.isnan(v)) else False


def _read_csv(path: Path) -> pd.DataFrame:
    if path.exists():
        return pd.read_csv(path, dtype={"batch_id": str})
    return pd.DataFrame(columns=CSV_COLUMNS)


def _append_new(csv: pd.DataFrame, b: pd.DataFrame, labels: pd.DataFrame, path: Path) -> pd.DataFrame:
    known = set(csv["batch_id"].astype(str))
    new = []
    for i, r in b.iterrows():
        if r["batch_id"] in known:
            continue
        lab = labels.loc[i]
        new.append(
            {
                "batch_id": r["batch_id"],
                "date": r["date"],
                "name": r["name"],
                **{c: lab.get(c) for c in ("include", *LABELS)},
                "true_distance_m": lab.get("true_distance_m", ""),
                "comment": "",
            }
        )
    if new or not path.exists():
        csv = pd.concat([csv, pd.DataFrame(new, columns=CSV_COLUMNS)], ignore_index=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        csv.to_csv(path, index=False)
    return csv


def select_batches(
    batches: pd.DataFrame,
    since: str | None = None,
    until: str | None = None,
    rig: str | list[str] | None = None,
    name_contains: str | list[str] | None = None,
    ids: list[str] | None = None,
    radio: dict | None = None,
    include_only: bool = True,
) -> pd.DataFrame:
    """Filter the batch table. Dates are ``YYYY-MM-DD`` (inclusive), ``ids`` may be id prefixes."""
    keep = pd.Series(True, index=batches.index)
    if include_only:
        keep &= batches["include"] & (batches["n_runs"] > 0)
    if since:
        keep &= batches["date"] >= since
    if until:
        keep &= batches["date"] <= until
    if rig:
        keep &= batches["rig"].isin([rig] if isinstance(rig, str) else rig)
    if name_contains:
        pats = [name_contains] if isinstance(name_contains, str) else name_contains
        keep &= batches["name"].str.lower().apply(lambda n: any(p.lower() in n for p in pats))
    if ids:
        keep &= batches["batch_id"].apply(lambda b: any(b.startswith(i) for i in ids))
    for col, value in (radio or {}).items():
        keep &= batches[col] == value
    return batches[keep].copy()


# -------------------------------------------------------------------------------------------- runs


def load_runs(batches: pd.DataFrame) -> pd.DataFrame:
    """One row per completed run of the given batches, with the host's own health counters."""
    rows = []
    for b in batches.itertuples():
        m = json.loads((Path(b.folder) / "manifest.json").read_text())
        for r in m.get("runs", []):
            if r.get("state") != "completed" or not r.get("session"):
                continue
            health = r.get("health_delta") or {}
            rows.append(
                {
                    "batch_id": b.batch_id,
                    "batch": b.batch,
                    "run_id": r["run_id"],
                    "run": f"{b.short}/{r['run_id']}",
                    "path": str(Path(b.folder) / r["session"] / "telemetry.ndjson"),
                    "started_at": pd.Timestamp(r["started_at"]),
                    "duration_s": r.get("duration_s"),
                    "start_direction": r.get("direction"),
                    "host_yield_pct": r.get("sample_yield_pct"),
                    "host_sequence_gaps": health.get("sequence_gaps"),
                    "host_malformed": health.get("malformed_lines"),
                    "host_dropped": (health.get("tx_telemetry_dropped") or 0)
                    + (health.get("rx_telemetry_dropped") or 0),
                }
            )
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------------------- samples


def _read_run(path: Path, cache: bool) -> pd.DataFrame:
    stat = path.stat()
    key = (
        CACHE_DIR
        / f"{path.parent.parent.parent.name}_{path.parent.name}_{stat.st_size}_{stat.st_mtime_ns}.pkl"
    )
    if cache and key.exists():
        try:
            with key.open("rb") as f:
                version, df = pickle.load(f)
            if version == _CACHE_VERSION:
                return df
        except Exception:  # noqa: BLE001 - a broken cache file is simply rebuilt
            pass
    records = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.startswith('{"type":"range"') or line.startswith('{"type": "range"'):
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    cols = ["v", "board", "peer", "seq", "time_ms", "host_time", "raw_m", "valid", "direction",
            "radio_revision", "ipatov_fp_index", *CIR, *TIMING, *PEER_RAW, *TEMPS, "boot"]  # fmt: skip
    df = pd.DataFrame(records).reindex(columns=cols)
    df["host_time"] = pd.to_datetime(df["host_time"], format="ISO8601", utc=True)
    for prefix, (count, power, f, dgc) in {
        "": ("ipatov_accum_count", "ipatov_power", "ipatov_f", "ipatov_dgc"),
        "pl_": ("pl_accum", "pl_power", "pl_f", "pl_dgc"),
        "fn_": ("fn_accum", "fn_power", "fn_f", "fn_dgc"),
    }.items():
        levels = physics.receive_levels(df[count], df[power], df[f + "1"], df[f + "2"], df[f + "3"], df[dgc])
        for name, values in levels.items():
            df[prefix + name] = values
    if cache:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with key.open("wb") as f:
            pickle.dump((_CACHE_VERSION, df), f)
    return df


def load_samples(
    batches: pd.DataFrame, runs: pd.DataFrame | None = None, settle_s: float = 0.0, cache: bool = True
) -> pd.DataFrame:
    """Every valid range sample of the completed runs of ``batches``, with derived columns.

    Derived (never replacing a recorded field): ``err_m`` (raw_m - distance_m), ``t_s`` (host time
    since run start), ``segment`` (index of the direction block inside the run), ``unit`` (run/segment
    key: the independent unit for statistics), ``t_seg_s`` (device time since segment start), ``dt_ms``,
    ``dseq``, ``range_full_m`` (unrounded range from the DS-TWR intervals), ``clock_ppm`` /
    ``clock_ppm_lowid``, ``fp_phase`` / ``fp_tap`` (first path position), and the batch labels in
    ``SAMPLE_BATCH_COLUMNS`` plus any tag columns.
    ``settle_s`` drops the first seconds of every segment (declare it before looking at results).
    """
    runs = load_runs(batches) if runs is None else runs
    bcols = [c for c in SAMPLE_BATCH_COLUMNS if c in batches] + _tag_columns(batches)
    binfo = batches.set_index("batch_id")[bcols]
    frames = []
    for r in runs.itertuples():
        df = _read_run(Path(r.path), cache)
        if df.empty:
            continue
        df = df[df["valid"].fillna(False).astype(bool)].copy()
        if df.empty:
            continue
        df.insert(0, "batch_id", r.batch_id)
        df.insert(1, "run_id", r.run_id)
        df.insert(2, "run", r.run)
        if df["direction"].isna().all():
            df["direction"] = np.where(df["board"] == df["board"].iloc[0], "forward", "reverse")
        df["segment"] = (df["direction"] != df["direction"].shift()).cumsum() - 1
        df["unit"] = r.run + "/s" + df["segment"].astype(str)
        # Device clocks differ per board, so run time comes from host arrival; inside a segment (one
        # initiator) the device clock is used, it has no USB/serial latency.
        df["t_s"] = (df["host_time"] - df["host_time"].iloc[0]).dt.total_seconds()
        df["t_seg_s"] = (df["time_ms"] - df.groupby("segment")["time_ms"].transform("first")) / 1000.0
        df["dt_ms"] = df.groupby("segment")["time_ms"].diff()
        df["dseq"] = df.groupby("segment")["seq"].diff()
        if settle_s > 0:
            df = df[df["t_seg_s"] >= settle_s]
        frames.append(df)
    if not frames:
        raise ValueError("no samples in the selected batches")
    s = pd.concat(frames, ignore_index=True)
    s = s.join(binfo, on="batch_id")
    s["err_m"] = s["raw_m"] - s["distance_m"]
    t = s[TIMING].to_numpy(float).T
    s["range_full_m"] = physics.range_m(*t)
    s["err_full_m"] = s["range_full_m"] - s["distance_m"]
    s["clock_ppm"] = physics.clock_offset_ppm(*t)  # initiator vs responder: flips sign with direction
    low = s["board"] < s["peer"]
    s["clock_ppm_lowid"] = np.where(low, s["clock_ppm"], -s["clock_ppm"])  # lower board id vs the other
    s["fp_phase"] = physics.fp_phase(s["ipatov_fp_index"])
    for p in ("pl_", "fn_"):  # responder receptions (v3 records; NaN otherwise)
        s[f"{p}fp_phase"] = physics.fp_phase(s[f"{p}fp_index"])
        s[f"{p}fp_tap"] = physics.fp_tap(s[f"{p}fp_index"])
    w = physics.rx_timestamp_weights(*t)
    s["w_ans_rx"], s["w_poll_rx"], s["w_final_rx"] = w["w_answer_rx"], w["w_poll_rx"], w["w_final_rx"]
    s["has_v3"] = s["pl_fp_index"].notna()
    for b in (1, 2):  # die temperature per board, whichever role it had in the exchange
        mine = np.where(s["board"] == b, s["temp_init_c"], np.nan)
        s[f"temp_b{b}_c"] = np.where(s["peer"] == b, s["temp_resp_c"], mine)
    s["fp_tap"] = physics.fp_tap(s["ipatov_fp_index"])
    s["initiator"] = "b" + s["board"].astype("Int64").astype(str)
    for col in ("batch_id", "run", "unit", "batch", "direction", "initiator"):
        s[col] = s[col].astype("category")
    return s


def _tag_columns(batches: pd.DataFrame) -> list[str]:
    """Label columns created from free-form tags or added by hand to the conditions CSV."""
    hidden = ("ant_dly", "fw_b", "boot_b")
    return [c for c in batches.columns if c not in BATCH_FIELDS and not c.startswith(hidden)]


# ----------------------------------------------------------------------------------------- dataset


@dataclass
class Dataset:
    """Batches, runs and samples of one selection, plus helpers to cut them into independent units."""

    batches: pd.DataFrame
    runs: pd.DataFrame
    samples: pd.DataFrame
    notes: list[str] = field(default_factory=list)

    def units(self, value: str = "err_m", by: str | None = None, df: pd.DataFrame | None = None):
        """``{group: [array per unit]}`` (a list when ``by`` is None): the input of every cluster test."""
        df = self.samples if df is None else df
        if by is None:
            return [g[value].to_numpy(float) for _, g in df.groupby("unit", observed=True, sort=False)]
        out: dict[object, list[np.ndarray]] = {}
        for (key, _), g in df.groupby([by, "unit"], observed=True, sort=False):
            out.setdefault(key, []).append(g[value].to_numpy(float))
        return out


def load(
    since: str | None = None,
    until: str | None = None,
    rig: str | list[str] | None = None,
    name_contains: str | list[str] | None = None,
    ids: list[str] | None = None,
    radio: dict | None = None,
    settle_s: float = 0.0,
    experiments: Path = EXPERIMENTS,
    conditions_csv: Path | None = CONDITIONS_CSV,
) -> Dataset:
    """Select batches and load their runs and samples in one call (see ``select_batches``)."""
    all_batches = load_batches(experiments, conditions_csv)
    batches = select_batches(all_batches, since, until, rig, name_contains, ids, radio)
    if batches.empty:
        raise ValueError("selection is empty: check SINCE / RIG / NAME filters and conditions.csv 'include'")
    runs = load_runs(batches)
    samples = load_samples(batches, runs, settle_s)
    return Dataset(batches.reset_index(drop=True), runs, samples)


# ------------------------------------------------------------------------------------------ CIR


def load_cir(ds: Dataset) -> pd.DataFrame:
    """Raw CIR windows (``cir.ndjson`` next to a run's telemetry), joined to their range samples.

    One row per window: ``re`` / ``im`` are arrays of the window's complex samples, ``first_tap`` the
    accumulator index of its first sample, plus the matching sample's ``err_m``, ``fp_gap_db`` and
    ``unit``. Empty (with the columns) when no run recorded windows: enable them with
    ``POST /api/radio/cir`` (``CIR`` firmware command) before the batch.
    """
    rows = []
    for r in ds.runs.itertuples():
        path = Path(r.path).parent / "cir.ndjson"
        if not path.exists():
            continue
        with path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    w = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rows.append({**w, "run": r.run, "batch_id": r.batch_id})
    cols = ["run", "board", "seq", "fp_index", "first_tap", "re", "im", "boot"]
    if not rows:
        return pd.DataFrame(columns=cols)
    cir = pd.DataFrame(rows)
    keep = [
        "run",
        "board",
        "seq",
        "unit",
        "err_m",
        "fp_gap_db",
        "rx_power_dbm",
        "fp_phase",
        "t_s",
        "direction",
    ]
    keys = ds.samples[keep].assign(run=lambda d: d["run"].astype(str))
    cir["run"] = cir["run"].astype(str)
    return cir.merge(keys, on=["run", "board", "seq"], how="left")


# ----------------------------------------------------------------------------------------- quality


def run_quality(
    ds: Dataset, min_samples: int = 200, min_yield_pct: float = 90.0, min_diag: float = 0.95
) -> pd.DataFrame:
    """Per-run acquisition health computed from the samples themselves, with pass/fail gates.

    ``missing`` = sequence numbers skipped inside a segment, ``backsteps`` = non-increasing device time,
    ``outliers`` = samples further than 8 MAD-sigma from the run median (flagged, never removed),
    ``reboots`` = boot-id changes of a board inside the run (such a run fails the gate: radio revisions
    and clocks restarted), ``v3_coverage`` = share of samples carrying the responder diagnostics.
    """
    s = ds.samples
    rows = []
    for run, g in s.groupby("run", observed=True, sort=False):
        e = g["err_m"].to_numpy()
        mad = 1.4826 * np.median(np.abs(e - np.median(e)))
        dt = g["dt_ms"].dropna()
        rows.append(
            {
                "run": run,
                "batch": g["batch"].iloc[0],
                "n": len(g),
                "segments": g["segment"].nunique(),
                "duration_s": float(g["t_s"].iloc[-1]),
                "rate_hz": float(1000.0 / dt.mean()) if len(dt) else np.nan,
                "dt_p99_ms": float(dt.quantile(0.99)) if len(dt) else np.nan,
                "missing": int((g["dseq"].dropna().clip(lower=1) - 1).sum()),
                "backsteps": int((dt <= 0).sum()),
                "diag_coverage": float(g["fp_gap_db"].notna().mean()),
                "outliers": int((np.abs(e - np.median(e)) > 8 * mad).sum()) if mad > 0 else 0,
                "reboots": int(max(0, g.groupby("board", observed=True)["boot"].nunique().max() - 1))
                if g["boot"].notna().any()
                else 0,
                "v3_coverage": float(g["pl_fp_index"].notna().mean()),
            }
        )
    q = pd.DataFrame(rows).merge(
        ds.runs[["run", "host_yield_pct", "host_malformed", "host_dropped"]], on="run"
    )
    q["yield_pct"] = 100.0 * q["n"] / (q["n"] + q["missing"])
    q["ok"] = (q["n"] >= min_samples) & (q["yield_pct"] >= min_yield_pct) & (q["diag_coverage"] >= min_diag)
    q["ok"] &= (q["backsteps"] == 0) & (q["reboots"] == 0)
    return q


def apply_quality(ds: Dataset, quality: pd.DataFrame) -> Dataset:
    """Drop runs that failed ``run_quality`` (recorded in ``ds.notes``)."""
    bad = set(quality.loc[~quality["ok"], "run"])
    if not bad:
        return ds
    samples = ds.samples[~ds.samples["run"].isin(bad)].copy()
    for col in ("run", "unit", "batch", "batch_id"):
        samples[col] = samples[col].cat.remove_unused_categories()
    notes = [*ds.notes, f"dropped {len(bad)} runs failing quality gates: {sorted(bad)}"]
    return Dataset(ds.batches, ds.runs[~ds.runs["run"].isin(bad)], samples, notes)


def load_checked(
    min_samples: int = 200, min_yield_pct: float = 90.0, min_diag: float = 0.95, **select
) -> Dataset:
    """``load(**select)`` then drop runs failing ``run_quality``; prints a one-paragraph summary."""
    ds = load(**select)
    q = run_quality(ds, min_samples, min_yield_pct, min_diag)
    ds = apply_quality(ds, q)
    s = ds.samples
    print(
        f"{s['batch'].nunique()} batches, {s['run'].nunique()} runs, {s['unit'].nunique()} units, "
        f"{len(s):,} samples ({s['date'].min()} .. {s['date'].max()}); "
        f"runs failing gates: {int((~q['ok']).sum())}"
    )
    for n in ds.notes:
        print("  note:", n)
    return ds


def varying_factors(batches: pd.DataFrame) -> list[str]:
    """Label / radio columns that take more than one value in the selection: the candidate factors."""
    cand = [*LABELS, "distance_m", *RADIO, "swap_mode", *_tag_columns(batches)]
    return [c for c in dict.fromkeys(cand) if c in batches and batches[c].astype(str).nunique() > 1]
