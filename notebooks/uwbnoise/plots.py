"""Figures shared by several notebooks (matplotlib). Each function draws on a given axis and returns it.

Colours follow a fixed categorical order (never cycled by rank) so a condition keeps its colour
across figures; text stays neutral ink.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats as sps

from . import stats as ns

PALETTE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#d9d8d4"


def apply_style() -> None:
    plt.rcParams.update(
        {
            "axes.prop_cycle": plt.cycler(color=PALETTE),
            "text.color": INK,
            "axes.labelcolor": INK,
            "axes.edgecolor": MUTED,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "grid.color": GRID,
            "lines.linewidth": 1.6,
        }
    )


def colors_for(keys: Sequence[object]) -> dict[object, str]:
    """Stable colour per entity (first appearance order); a 9th+ entity reuses grey."""
    return {k: PALETTE[i] if i < len(PALETTE) else "#8a8984" for i, k in enumerate(keys)}


def _ax(ax):
    return ax if ax is not None else plt.subplots()[1]


# ------------------------------------------------------------------------------------ time domain


def timeseries(
    df: pd.DataFrame, y: str = "err_m", t: str = "t_s", by: str = "direction", ax=None, roll: int = 40
):
    """Samples (faint) and a rolling mean (solid) per ``by`` level, in mm."""
    ax = _ax(ax)
    cols = colors_for(list(df[by].astype(str).unique()))
    for lvl, g in df.groupby(df[by].astype(str), sort=False):
        for _, seg in g.groupby("unit", observed=True, sort=False):
            ax.plot(seg[t], 1e3 * seg[y], ".", ms=1.5, alpha=0.25, color=cols[lvl])
            ax.plot(
                seg[t],
                1e3 * seg[y].rolling(roll, center=True, min_periods=roll // 4).mean(),
                color=cols[lvl],
                lw=1.6,
            )
        ax.plot([], [], color=cols[lvl], label=f"{by}={lvl}")
    ax.axhline(0, color=MUTED, lw=0.6)
    ax.set(xlabel=f"{t} [s]", ylabel=f"{y} [mm]")
    ax.legend(loc="upper right")
    return ax


def hist_with_fits(
    x: np.ndarray,
    families: Sequence[str] = ("normal", "student_t"),
    ax=None,
    bins: int = 80,
    gmm_max_components: int = 6,
):
    """Density histogram (mm) with maximum-likelihood fits of the requested families."""
    ax = _ax(ax)
    x = np.asarray(x, float)
    ax.hist(1e3 * x, bins, density=True, color="#c9c8c3", edgecolor="none")
    grid = np.linspace(x.min(), x.max(), 400)
    for i, fam in enumerate(families):
        f = ns.fit_family(fam, x, gmm_max_components=gmm_max_components)
        label = f"{fam} (BIC k={f.gm.n_components})" if fam == "gmm:auto" else fam
        ax.plot(1e3 * grid, np.exp(f.logpdf(grid)) / 1e3, color=PALETTE[i], label=label)  # per mm
    ax.set(xlabel="error [mm]", ylabel="density [1/mm]")
    ax.legend()
    return ax


def qq(x: np.ndarray, ax=None, label: str | None = None, color: str | None = None):
    """Normal QQ plot of the standardised sample (tails above/below the diagonal = heavier/lighter)."""
    ax = _ax(ax)
    x = np.sort(np.asarray(x, float))
    z = (x - x.mean()) / x.std()
    q = sps.norm.ppf((np.arange(1, len(z) + 1) - 0.5) / len(z))
    step = max(1, len(z) // 3000)
    ax.plot(q[::step], z[::step], ".", ms=2, color=color, label=label)
    lim = [min(q.min(), z.min()), max(q.max(), z.max())]
    ax.plot(lim, lim, color=MUTED, lw=0.8)
    ax.set(xlabel="normal quantile", ylabel="standardised error")
    return ax


def acf_panel(groups: Mapping[str, Sequence[np.ndarray]], nlags: int = 40, ax=None):
    """Mean ACF over units per group, with the white-noise band of the largest group."""
    ax = _ax(ax)
    band = 0.0
    for (name, runs), c in zip(groups.items(), PALETTE, strict=False):
        m, se, lim = ns.mean_acf(runs, nlags)
        ax.plot(range(1, nlags + 1), m[1:], "o-", ms=3, color=c, label=name)
        ax.fill_between(
            range(1, nlags + 1), m[1:] - 2 * se[1:], m[1:] + 2 * se[1:], color=c, alpha=0.15, lw=0
        )
        band = max(band, lim)
    ax.axhspan(-band, band, color=GRID, alpha=0.6, lw=0)
    ax.axhline(0, color=MUTED, lw=0.6)
    ax.set(xlabel="lag [samples]", ylabel="autocorrelation")
    ax.legend()
    return ax


def psd_panel(psds: Mapping[str, dict], ax=None):
    """Pooled Welch PSDs in mm²/Hz with their 95 % bands (log y)."""
    ax = _ax(ax)
    for (name, p), c in zip(psds.items(), PALETTE, strict=False):
        ax.semilogy(p["f"][1:], 1e6 * p["psd"][1:], color=c, label=name)
        ax.fill_between(p["f"][1:], 1e6 * p["lo"][1:], 1e6 * p["hi"][1:], color=c, alpha=0.15, lw=0)
    ax.set(xlabel="frequency [Hz]", ylabel="PSD [mm²/Hz]")
    ax.legend()
    return ax


def allan_panel(groups: Mapping[str, Sequence[np.ndarray]], fs: float, ax=None):
    """Allan deviation vs averaging time, with the white-noise 1/sqrt(tau) line of the first group."""
    ax = _ax(ax)
    first = None
    for (name, runs), c in zip(groups.items(), PALETTE, strict=False):
        taus = ns.log_taus(max(len(r) for r in runs))
        adev = ns.allan_deviation(runs, taus)
        t = np.array(taus) / fs
        ax.loglog(t, 1e3 * adev, "o-", ms=3, color=c, label=name)
        first = first or (t[0], adev[0], t)
    if first:
        t0, a0, t = first
        ax.loglog(t, 1e3 * a0 * np.sqrt(t0 / t), "--", color=MUTED, lw=1, label="white 1/√τ")
    ax.set(xlabel="averaging time τ [s]", ylabel="Allan deviation [mm]")
    ax.legend()
    return ax


# ----------------------------------------------------------------------------- relations / effects


def binned_curve(
    table: pd.DataFrame, ax=None, label: str | None = None, color: str | None = None, y_scale: float = 1e3
):
    """Bin means with ±2 cluster s.e. (from ``stats.binned_stats``)."""
    ax = _ax(ax)
    yerr = 2 * y_scale * table["se_cluster"].fillna(0)
    ax.errorbar(
        table["x"], y_scale * table["mean"], yerr=yerr, fmt="o-", ms=3, color=color, label=label, capsize=2
    )
    return ax


def unit_dots(
    summary: pd.DataFrame, by: str, col: str, ax=None, scale: float = 1e3, order: Sequence | None = None
):
    """One dot per unit (independent evidence) per group, with the group median as a bar."""
    ax = _ax(ax)
    order = list(order) if order is not None else list(dict.fromkeys(summary[by]))
    rng = np.random.default_rng(0)
    for i, lvl in enumerate(order):
        v = scale * summary.loc[summary[by] == lvl, col].to_numpy()
        ax.plot(
            i + rng.uniform(-0.15, 0.15, len(v)), v, "o", ms=4, alpha=0.6, color=PALETTE[i % len(PALETTE)]
        )
        if len(v):
            ax.hlines(np.median(v), i - 0.3, i + 0.3, color=INK, lw=1.5)
    ax.set_xticks(range(len(order)), [str(o) for o in order], rotation=20, ha="right", fontsize=8)
    return ax


def forest(effects: pd.DataFrame, floor: dict[str, float], fig_width: float = 15):
    """Δbias and σ ratio per comparison with 95 % cluster-bootstrap CIs; grey band = A/A floor.

    Filled markers are significant after correction, hollow are not.
    """
    e = effects.reset_index(drop=True)
    y = np.arange(len(e))[::-1]
    factors = list(dict.fromkeys(e["factor"]))
    cmap = colors_for(factors)
    col = e["factor"].map(cmap)
    fig, ax = plt.subplots(1, 2, figsize=(fig_width, 0.35 * len(e) + 1.6), sharey=True)
    panels = (
        (ax[0], 1e3 * e["mean_diff"], 1e3 * e["mean_diff_lo"], 1e3 * e["mean_diff_hi"], e["p_mean_diff_adj"],
         1e3 * floor["mean_diff"], "Δ bias, B − A [mm]"),
        (ax[1], e["log_std_ratio"], e["log_std_ratio_lo"], e["log_std_ratio_hi"], e["p_log_std_ratio_adj"],
         floor["log_std_ratio"], "log σ ratio, B / A"),
    )  # fmt: skip
    for a_, val, lo, hi, p, fl, title in panels:
        if np.isfinite(fl):
            a_.axvspan(-fl, fl, color=GRID, alpha=0.7, lw=0, label="A/A floor")
        a_.hlines(y, lo, hi, color=col, lw=1.6)
        a_.scatter(val, y, s=36, zorder=3, facecolors=np.where(p < 0.05, col, "white"), edgecolors=col)
        a_.axvline(0, color=MUTED, lw=0.6)
        a_.set_title(title)
    labels = (e["factor"] + ": " + e["b"] + "  vs  " + e["a"]).str.slice(0, 90)
    ax[0].set_yticks(y, labels, fontsize=7)
    ax[0].legend(loc="lower right")
    fig.tight_layout()
    return fig


def response(
    table: pd.DataFrame, x: str, y: str, yerr: str | None = None, ax=None, label=None, color=None, scale=1e3
):
    """A response curve (one point per level) with error bars, e.g. bias vs distance."""
    ax = _ax(ax)
    err = None if yerr is None else scale * table[yerr]
    ax.errorbar(table[x], scale * table[y], yerr=err, fmt="o-", ms=4, capsize=3, color=color, label=label)
    ax.set(xlabel=x)
    return ax


def compare_panel(a: Sequence[np.ndarray], b: Sequence[np.ndarray], labels: tuple[str, str] = ("A", "B")):
    """Shape (centred), ECDF, unit means and unit σ of two datasets side by side (in mm)."""
    xa, xb = np.concatenate(a), np.concatenate(b)
    fig, ax = plt.subplots(1, 4, figsize=(17, 3.6))
    lim = np.percentile(np.abs(np.concatenate([xa - np.median(xa), xb - np.median(xb)])), 99.5)
    bins = np.linspace(-lim, lim, 60)
    for x, lab, c in ((xa, labels[0], PALETTE[0]), (xb, labels[1], PALETTE[1])):
        ax[0].hist(1e3 * (x - np.median(x)), 1e3 * bins, density=True, histtype="step", color=c, label=lab)
        srt = np.sort(x)
        ax[1].plot(1e3 * srt, np.linspace(0, 1, len(srt)), color=c, label=lab)
    for i, (runs, c) in enumerate(((a, PALETTE[0]), (b, PALETTE[1]))):
        ax[2].plot(np.full(len(runs), i), [1e3 * np.mean(r) for r in runs], "o", alpha=0.6, color=c)
        ax[3].plot(np.full(len(runs), i), [1e3 * np.std(r, ddof=1) for r in runs], "o", alpha=0.6, color=c)
    ax[0].set(title="shape (each centred on its median) [mm]")
    ax[0].legend()
    ax[1].set(title="ECDF, uncentred [mm]")
    for a_, t in ((ax[2], "unit means [mm]"), (ax[3], "unit σ [mm]")):
        a_.set(title=t, xlim=(-0.5, 1.5))
        a_.set_xticks([0, 1], [labels[0][:30], labels[1][:30]], fontsize=7)
    fig.tight_layout()
    return fig
