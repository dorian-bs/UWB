"""Campaign design: how much data is needed, in which order to record it, and synthetic dry runs.

Power is computed with a two-level (batch > unit) model estimated from the data already recorded:
the mean of a condition measured with ``B`` batches of ``R`` units has variance
``sd_batch^2 / B + sd_unit^2 / (B R)``, where ``sd_unit`` is the spread of unit means inside a batch
(it already contains the within-unit noise after autocorrelation) and ``sd_batch`` the extra spread
between replicate batches. More samples per unit help only through ``sd_unit``; only more *batches*
beat ``sd_batch``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np
import pandas as pd
from scipy import stats

from .data import RADIO, Dataset


def nested_sds(summary: pd.DataFrame, col: str) -> dict[str, float]:
    """``sd_unit`` (within batch) and ``sd_batch`` (between batches, method of moments) of a unit statistic.

    ``summary`` has one row per unit with ``batch`` and ``col`` (e.g. ``mean`` or ``log_std``) and should
    come from replicate batches of one condition (or be centred per condition beforehand).
    """
    g = summary.groupby("batch", observed=True)[col]
    sd_unit = float(np.sqrt(np.mean(g.var(ddof=1).dropna())))
    r_bar = float(g.size().mean())
    var_b = float(g.mean().var(ddof=1)) if g.ngroups > 1 else np.nan
    sd_batch = float(np.sqrt(max(var_b - sd_unit**2 / r_bar, 0.0))) if np.isfinite(var_b) else np.nan
    return {"sd_unit": sd_unit, "sd_batch": sd_batch, "units_per_batch": r_bar, "batches": int(g.ngroups)}


def mde(
    sd_batch: float, sd_unit: float, batches: int, units: int, alpha: float = 0.05, power: float = 0.8
) -> float:
    """Smallest difference between two conditions detectable with ``batches`` x ``units`` each."""
    z = stats.norm.ppf(1 - alpha / 2) + stats.norm.ppf(power)
    return float(z * np.sqrt(2 * (sd_batch**2 / batches + sd_unit**2 / (batches * units))))


def mde_grid(
    sd_batch: float, sd_unit: float, batches: Sequence[int], units: Sequence[int], **kw
) -> pd.DataFrame:
    """``mde`` for every (batches, units-per-batch) combination."""
    return pd.DataFrame(
        {u: [mde(sd_batch, sd_unit, b, u, **kw) for b in batches] for u in units},
        index=pd.Index(batches, name="batches per condition"),
    ).rename_axis(columns="units per batch")


# -------------------------------------------------------------------------------------- schedule


def schedule(
    conditions: Sequence[dict],
    replicates: int,
    seed: int = 0,
    reference: dict | None = None,
    prefix: str = "",
    fixed: dict | None = None,
) -> pd.DataFrame:
    """Randomised block order: every block holds each condition once, in a fresh random order.

    Blocks balance slow drift (warm-up, temperature, the day) across conditions; a ``reference``
    condition at the start of every block measures that drift directly. ``fixed`` tags are added to
    every row (e.g. ``{"rig": "rig2"}``). The ``notes`` column is what to type in the dashboard notes
    field so ``data.parse_tags`` labels the batch without any manual CSV work; radio settings
    (``data.RADIO`` keys) are left out of it because the manifest records them already.
    """
    rng = np.random.default_rng(seed)
    if reference is not None:
        conditions = [c for c in conditions if c != reference]  # the reference opens every block already
    rows = []
    for block in range(1, replicates + 1):
        order = list(rng.permutation(len(conditions)))
        items = ([("reference", reference)] if reference else []) + [("test", conditions[i]) for i in order]
        for role, cond in items:
            tags = {**(fixed or {}), **cond}
            label = " ".join(f"{k}={_fmt(v)}" for k, v in cond.items())
            rows.append(
                {
                    "order": len(rows) + 1,
                    "block": block,
                    "role": role,
                    "name": f"{prefix}{label} b{block}".strip(),
                    "notes": " ".join(f"{k}={_fmt(v)}" for k, v in tags.items() if k not in RADIO),
                    **cond,
                }
            )
    return pd.DataFrame(rows)


def _fmt(v: object) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v)


# -------------------------------------------------------------------------------------- dry runs


def synthetic_sweep(
    ds: Dataset,
    factor: str,
    levels: Sequence[float],
    bias: Callable[[float], float],
    scale: Callable[[float], float],
    seed: int = 0,
    extra: Callable[[pd.DataFrame, float], pd.DataFrame] | None = None,
) -> Dataset:
    """A *fake* sweep built from real units: at each level, ``err' = bias(level) + scale(level) * err``.

    Applied to every error column present (``err_m``, ``err_full_m``, ``err_pc_m``).

    For dry-running sweep analyses before the data exists (the answer is known, so the pipeline can
    be checked). Batch labels get a ``SYNTH`` prefix; never mix the result with real data.
    """
    rng = np.random.default_rng(seed)
    frames, batches = [], []
    for lvl in levels:
        s = ds.samples.copy()
        for col in ("batch", "unit", "run", "batch_id"):
            s[col] = f"SYNTH {factor}={lvl:g} " + s[col].astype(str)
        s[factor] = lvl
        noise = rng.normal(0, 1e-6, len(s))
        for col in ("err_m", "err_full_m", "err_pc_m"):
            if col in s:
                s[col] = bias(lvl) + scale(lvl) * s[col] + noise
        if extra is not None:
            s = extra(s, lvl)
        frames.append(s)
        b = ds.batches.copy()
        b["batch"] = f"SYNTH {factor}={lvl:g} " + b["batch"].astype(str)
        b[factor] = lvl
        batches.append(b)
    samples = pd.concat(frames, ignore_index=True)
    for col in ("batch", "unit", "run", "batch_id"):
        samples[col] = samples[col].astype("category")
    return Dataset(pd.concat(batches, ignore_index=True), ds.runs, samples, ["SYNTHETIC dry-run data"])
