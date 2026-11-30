"""Condition effects with proof: A/A noise floor, matched contrasts, cluster tests, credibility.

A *condition* is one combination of factor values (e.g. ``jitter_ms=3|swap_mode=off|direction=forward``).
Its dataset is every unit (run segment) of every batch recorded under it. Two rules keep claims honest:

1. Tests permute / resample whole units (``stats.cluster_permutation_test``), never samples.
2. Unit-level tests cannot see batch effects (re-mounting, warm-up, another hour). The A/A floor is the
   largest difference observed between *replicate batches of the same condition*; an effect is called
   **credible** only when it is significant after multiple-comparison correction *and* exceeds that floor.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd

from . import stats as ns

Datasets = dict[str, dict[str, list[np.ndarray]]]  # condition -> batch -> units

# Short names used in condition keys (plots stay readable); unknown factors keep their column name.
ABBREV = {
    "distance_m": "d", "jitter_ms": "jit", "swap_mode": "swap", "direction": "dir", "tx_power_db": "P",
    "preamble": "pre", "rate_hz": "f", "channel": "ch", "data_rate": "kbps", "tx_yaw_deg": "txyaw",
    "rx_yaw_deg": "rxyaw", "obstacle": "obst", "initiator": "init",
}  # fmt: skip


def condition_key(df: pd.DataFrame, factors: Sequence[str]) -> pd.Series:
    """``"f1=v1|f2=v2"`` per row; numbers are printed compactly so keys are stable across files."""

    def fmt(v: object) -> str:
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return f"{v:g}" if isinstance(v, float) else str(v)

    parts = [df[f].map(lambda v, f=f: f"{ABBREV.get(f, f)}={fmt(v)}") for f in factors]
    out = parts[0].astype(str)
    for p in parts[1:]:
        out = out + "|" + p.astype(str)
    return out


def condition_datasets(samples: pd.DataFrame, factors: Sequence[str], value: str = "err_m") -> Datasets:
    """Group samples into ``{condition: {batch: [unit arrays]}}``."""
    key = condition_key(samples, factors)
    out: Datasets = {}
    for (c, b, _), g in samples.groupby([key, samples["batch"], samples["unit"]], observed=True, sort=False):
        out.setdefault(c, {}).setdefault(str(b), []).append(g[value].to_numpy(float))
    return out


def pooled(datasets: Datasets, cond: str) -> list[np.ndarray]:
    return [u for units in datasets[cond].values() for u in units]


def inventory(samples: pd.DataFrame, factors: Sequence[str]) -> pd.DataFrame:
    """Batches, units and samples per condition: what can be compared, and what lacks replicates."""
    key = condition_key(samples, factors)
    g = samples.groupby(key, observed=True)
    out = pd.DataFrame(
        {
            "batches": g["batch"].nunique(),
            "units": g["unit"].nunique(),
            "samples": g.size(),
            "err_mm": 1e3 * g["err_m"].mean(),
        }
    )
    out["replicated"] = out["batches"] >= 2
    return out.rename_axis("condition")


# ---------------------------------------------------------------------------------------- floor


def aa_floor(datasets: Datasets) -> tuple[pd.DataFrame, dict[str, float]]:
    """Replicate-batch (A/A) differences for every condition with >= 2 batches, and the floor.

    The floor is the largest |bias difference| and |log sigma ratio| seen between replicates, plus
    the pooled between-batch SD of the bias from ``variance_components`` (needs >= 3 batches).
    """
    rows, vcs = [], []
    for cond, batches in datasets.items():
        if len(batches) < 2:
            continue
        aa = ns.aa_effects(batches)
        aa.insert(0, "condition", cond)
        rows.append(aa)
        if all(len(u) >= 2 for u in batches.values()):
            vcs.append(ns.variance_components(batches))
    if not rows:
        return pd.DataFrame(), {
            "mean_diff": np.nan,
            "log_std_ratio": np.nan,
            "sd_between_batch": np.nan,
            "pairs": 0,
        }
    aa = pd.concat(rows, ignore_index=True)
    floor = {
        "mean_diff": float(aa["mean_diff"].abs().max()),
        "log_std_ratio": float(aa["log_std_ratio"].abs().max()),
        "sd_between_batch": float(np.sqrt(np.mean([v["between_batch"] for v in vcs]))) if vcs else np.nan,
        "sd_between_run": float(np.sqrt(np.mean([v["between_run"] for v in vcs]))) if vcs else np.nan,
        "sd_within_run": float(np.sqrt(np.mean([v["within_run"] for v in vcs]))) if vcs else np.nan,
        "pairs": len(aa),
    }
    return aa, floor


# ------------------------------------------------------------------------------------ contrasts


def parse_condition(cond: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in cond.split("|"))


def contrasts(
    conditions: Sequence[str], factor: str, mode: str = "adjacent", reference: str | None = None
) -> list[tuple[str, str]]:
    """Pairs of conditions that differ *only* in ``factor`` (every other factor matched).

    ``mode="adjacent"`` compares neighbouring levels (numeric order when possible) - good for sweeps;
    ``mode="reference"`` compares every level against ``reference`` (default: the first level).
    """
    factor = ABBREV.get(factor, factor)
    groups: dict[tuple, dict[str, str]] = {}
    for c in conditions:
        p = parse_condition(c)
        if factor not in p:
            raise KeyError(f"factor {factor!r} is not part of the condition key")
        rest = tuple(sorted((k, v) for k, v in p.items() if k != factor))
        groups.setdefault(rest, {})[p[factor]] = c

    def order(v: str) -> tuple:
        try:
            return (0, float(v), "")
        except ValueError:
            return (1, 0.0, v)

    pairs = []
    for levels in groups.values():
        lv = sorted(levels, key=order)
        if len(lv) < 2:
            continue
        if mode == "adjacent":
            pairs += [(levels[a], levels[b]) for a, b in zip(lv[:-1], lv[1:], strict=True)]
        else:
            ref = reference if reference in levels else lv[0]
            pairs += [(levels[ref], levels[v]) for v in lv if v != ref]
    return pairs


def effects_table(
    datasets: Datasets,
    pairs: Sequence[tuple[str, str]],
    floor: dict[str, float],
    factor: str = "",
    correction: str = "holm",
    n_perm: int = 4000,
    n_boot: int = 4000,
    seed: int = 0,
) -> pd.DataFrame:
    """Cluster tests for every pair (B vs A) with adjusted p-values, A/A floor flags and a verdict."""
    if not pairs:
        return pd.DataFrame()
    data = {c: pooled(datasets, c) for p in pairs for c in p}
    df = ns.pairwise_compare(data, pairs, correction, n_perm, n_boot, seed)
    df.insert(0, "factor", factor)
    df["batches_a"] = [len(datasets[a]) for a in df["a"]]
    df["batches_b"] = [len(datasets[b]) for b in df["b"]]
    df["above_floor_mean"] = df["mean_diff"].abs() > floor["mean_diff"]
    df["above_floor_scale"] = df["log_std_ratio"].abs() > floor["log_std_ratio"]
    df["credible_bias"] = (df["p_mean_diff_adj"] < 0.05) & df["above_floor_mean"]
    df["credible_scale"] = (df["p_log_std_ratio_adj"] < 0.05) & df["above_floor_scale"]
    return df


def readable(df: pd.DataFrame) -> pd.DataFrame:
    """Millimetres and sigma ratios, the columns a human reads first."""
    if df.empty:
        return df
    return pd.DataFrame(
        {
            "factor": df["factor"],
            "A": df["a"],
            "B": df["b"],
            "units A/B": df["n_runs_a"].astype(str) + "/" + df["n_runs_b"].astype(str),
            "batches A/B": df["batches_a"].astype(str) + "/" + df["batches_b"].astype(str),
            "Δbias mm": 1e3 * df["mean_diff"],
            "CI lo": 1e3 * df["mean_diff_lo"],
            "CI hi": 1e3 * df["mean_diff_hi"],
            "p_adj": df["p_mean_diff_adj"],
            "credible bias": df["credible_bias"],
            "σ ratio": np.exp(df["log_std_ratio"]),
            "σr lo": np.exp(df["log_std_ratio_lo"]),
            "σr hi": np.exp(df["log_std_ratio_hi"]),
            "p_adj σ": df["p_log_std_ratio_adj"],
            "credible σ": df["credible_scale"],
            "shape KS": df["shape_ks"],
            "p_adj shape": df["p_shape_ks_adj"],
        }
    ).round(4)


def readjust(effects: pd.DataFrame, floor: dict[str, float], correction: str = "holm") -> pd.DataFrame:
    """Re-apply the correction over the *whole family* of comparisons made in a notebook."""
    e = effects.copy()
    for col in ("p_mean_diff", "p_log_std_ratio", "p_shape_ks"):
        e[f"{col}_adj"] = ns.adjust_pvalues(e[col].to_numpy(), correction)
    e["credible_bias"] = (e["p_mean_diff_adj"] < 0.05) & (e["mean_diff"].abs() > floor["mean_diff"])
    e["credible_scale"] = (e["p_log_std_ratio_adj"] < 0.05) & (
        e["log_std_ratio"].abs() > floor["log_std_ratio"]
    )
    return e
