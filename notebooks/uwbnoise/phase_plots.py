"""Figures of notebook 03a (first-path phase). Each function draws a figure from samples and returns it.

Colours: board 1 = first palette colour, board 2 = second; grey = uncorrected / reference, green = corrected.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from . import phase, plots
from . import stats as ns

B1, B2, GOOD = plots.PALETTE[0], plots.PALETTE[1], plots.PALETTE[2]
BOARD_COLOR = {"b1": B1, "b2": B2, 1: B1, 2: B2}
GRID = np.linspace(0, 1, 200)


def _heat(ax, h, extent=(0, 1, 0, 1), log=True, **kw):
    ax.imshow(np.log10(h + 1) if log else h, origin="lower", extent=extent, aspect="auto", **kw)


# ------------------------------------------------------------------------------- 1. anatomy


def anatomy(s: pd.DataFrame, initiator: str = "b1") -> plt.Figure:
    """Where the phase lives inside the timestamps: ra mod 64 vs fp phase, the 8-DTU steps, the 512 grid."""
    g = s[s["initiator"] == initiator]
    fp = (np.rint(g["ipatov_fp_index"].to_numpy()) % 64).astype(int)
    ra = (np.rint(g["ra_dtu"].to_numpy()) % 64).astype(int)
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    h = np.zeros((64, 64))
    np.add.at(h, (ra, fp), 1)
    _heat(ax[0], h, extent=(0, 64, 0, 64), cmap="viridis")
    ax[0].set(
        xlabel="fp_index mod 64  (first-path phase, 1/64 tap)",
        ylabel="ra_dtu mod 64  (timestamp, DTU)",
        title="sub-tap part of the ANSWER timestamp = fp phase + constant",
    )
    step = phase.clock_step_dtu(s)
    for i, (ini, gi) in enumerate(s.groupby("initiator", observed=True)):
        st = step[gi.index]
        levels = sorted(st.unique())
        data = [gi.loc[st == lv, "clock_ppm"].to_numpy() for lv in levels]
        pos = np.array(levels) + (i - 0.5) * 2.6
        bp = ax[1].boxplot(
            data, positions=pos, widths=2.2, showfliers=False, patch_artist=True, manage_ticks=False
        )
        for patch in bp["boxes"]:
            patch.set(facecolor=BOARD_COLOR[ini], alpha=0.55)
        for med in bp["medians"]:
            med.set(color=plots.INK)
        ax[1].plot([], [], "s", color=BOARD_COLOR[ini], label=f"{ini} initiating")
    ax[1].set(
        xlabel="timestamp offset from fp_index [DTU] (steps of 8 = 1/8 tap)",
        ylabel="clock_ppm (initiator vs responder)",
        title="the steps follow the crystal offset (compensation)",
    )
    ax[1].legend()
    d = (np.rint(g["ra_dtu"].to_numpy()) - np.rint(g["ipatov_fp_index"].to_numpy())) % 512
    vals, cnt = np.unique(d, return_counts=True)
    ax[2].bar(vals, cnt / len(d), width=3, color=B1)
    ax[2].set(
        xlabel="(ra_dtu − fp_index) mod 512 [DTU]",
        ylabel="share of exchanges",
        title=f"{initiator}: one value, plus 1/8-tap steps (512 DTU = 8 ns coarse clock)",
    )
    fig.tight_layout()
    return fig


# --------------------------------------------------------------------------------- 2. the curve


def error_curve(s: pd.DataFrame, conds: Sequence[str], ccol: Mapping[str, str], k: int = 3) -> plt.Figure:
    """Error against fp phase: density cloud, K-harmonic curve per condition, σ per phase bin."""
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    big = s["cond"].value_counts().index[0]
    g = s[s["cond"] == big]
    hb = ax[0].hexbin(
        g["fp_phase"],
        1e3 * g["err_m"],
        gridsize=(48, 36),
        extent=(0, 1, -90, 90),
        bins="log",
        cmap="Greys",
        mincnt=1,
    )
    b = ns.binned_stats(g, "fp_phase", "err_m", 32)
    ax[0].plot(b["x"], 1e3 * b["mean"], color=B1, lw=2, label="mean")
    ax[0].fill_between(
        b["x"], 1e3 * (b["mean"] - b["std"]), 1e3 * (b["mean"] + b["std"]), color=B1, alpha=0.2, label="± 1σ"
    )
    ax[0].set(
        xlabel="fp_phase [tap]", ylabel="error [mm]", title=f"{big}: {len(g):,} exchanges", ylim=(-90, 90)
    )
    ax[0].legend(loc="upper right")
    plt.colorbar(hb, ax=ax[0], label="exchanges (log)")
    for c in conds:
        gc = s[s["cond"] == c]
        x = np.column_stack([np.ones(len(gc)), ns.harmonic_basis(gc["fp_phase"].to_numpy(), k)])
        coef = np.linalg.lstsq(x, gc["err_m"].to_numpy(), rcond=None)[0]
        ax[1].plot(
            GRID,
            1e3 * ns.harmonic_basis(GRID, k) @ coef[1:],
            color=ccol[c],
            label=f"{c}  (p2p {1e3 * np.ptp(ns.harmonic_basis(GRID, k) @ coef[1:]):.0f} mm)",
        )
        bs = ns.binned_stats(gc, "fp_phase", "err_m", 32)
        ax[2].plot(bs["x"], 1e3 * bs["std"], color=ccol[c])
    ax[1].set(
        xlabel="fp_phase [tap]",
        ylabel="mean error − offset [mm]",
        title=f"curve per condition ({k} harmonics)",
    )
    ax[1].legend(fontsize=6)
    ax[2].set(xlabel="fp_phase [tap]", ylabel="σ inside the phase bin [mm]", title="spread per phase bin")
    fig.tight_layout()
    return fig


# --------------------------------------------------------------------------- 3. pixel locking


def occupancy_vs_bias(s: pd.DataFrame, initiator: str = "b1") -> plt.Figure:
    """Phase histogram (left) and the bias it implies against the measured mean error (right)."""
    g = s[s["initiator"] == initiator]
    bins = phase.phase_bins(g)["ph_answer"].to_numpy()
    x = (np.arange(64) + 0.5) / 64
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    jitter = g["jitter_ms"].to_numpy()
    for i, key in enumerate(np.unique(jitter)):
        ax[0].plot(
            x, phase.occupancy(bins[jitter == key], 0), color=plots.PALETTE[i], label=f"jitter {key:g} ms"
        )
    ax[0].axhline(1, color=plots.MUTED, lw=0.8)
    ax[0].set(
        xlabel="fp_phase [tap]",
        ylabel="share of exchanges (1 = uniform)",
        title="the phase is not uniform, with or without jitter",
    )
    ax[0].legend()
    implied = phase.implied_bias_taps(bins)
    meas = pd.Series(g["err_m"].to_numpy()).groupby(bins).mean().reindex(range(64)).to_numpy()
    meas = meas - np.nanmean(meas)
    ax[1].plot(x, 1e3 * meas, "o", ms=4, color=plots.INK, label="measured mean error")
    ax[1].plot(
        x, 1e3 * phase.KAPPA_M * 0.5 * implied, color=B2, label="implied, ANSWER reception only (weight ½)"
    )
    ax[1].plot(x, 1e3 * phase.KAPPA_M * implied, color=GOOD, label="implied, weight 1")
    ax[1].set(
        xlabel="fp_phase [tap]", ylabel="mm", title="bias implied by the histogram vs the measured curve"
    )
    ax[1].legend(fontsize=7)
    r = np.corrcoef(meas, implied)[0, 1]
    slope = float(meas @ implied / (implied @ implied)) / phase.KAPPA_M
    ax[2].plot(1e3 * phase.KAPPA_M * implied, 1e3 * meas, "o", ms=4, color=B1)
    lim = 1e3 * phase.KAPPA_M * np.abs(implied).max() * 1.1
    ax[2].plot([-lim, lim], [-lim, lim], color=plots.MUTED, lw=0.8, label="measured = implied (weight 1)")
    ax[2].plot([-lim, lim], [-slope * lim, slope * lim], color=B2, lw=1, label=f"fit: {slope:.2f} × implied")
    ax[2].legend(fontsize=8)
    ax[2].set(
        xlabel="implied bias at weight 1 [mm]",
        ylabel="measured mean error [mm]",
        title=f"shape agrees (r = {r:.3f}), scale {slope:.2f} of weight 1",
    )
    fig.tight_layout()
    return fig


def toy(bias_fn, noise: float = 0.12) -> plt.Figure:
    """The equalisation on synthetic data with a known bias, without and with receiver noise."""
    fig, ax = plt.subplots(1, 2, figsize=(12, 3.8), sharey=True)
    for a, nz in zip(ax, (0.0, noise), strict=True):
        t = phase.toy_pixel_locking(bias_fn, noise_taps=nz)
        a.plot(t["phase"], t["truth"], color=plots.INK, lw=3, alpha=0.35, label="true bias")
        a.plot(t["phase"], t["recovered"], color=GOOD, label="recovered from the histogram only")
        a.set(
            xlabel="estimated phase [tap]",
            title=f"receiver noise {nz:g} tap (error scatter {t['scatter']:.2f} tap)",
        )
    ax[0].set_ylabel("bias [tap]")
    ax[0].legend()
    fig.tight_layout()
    return fig


def tables_overlay(tables: pd.DataFrame, weight: float = 0.5) -> plt.Figure:
    """Implied answer-reception term of every (batch, board) on one axis per board.

    ``tables``: columns ``board`` (1/2), ``label``, ``group`` (main/check/alt/exception), ``table`` (64 taps).
    """
    colors = {"main": GOOD, "check": plots.MUTED, "alt": plots.PALETTE[3], "exception": plots.PALETTE[7]}
    fig, ax = plt.subplots(1, 2, figsize=(13, 4), sharey=True)
    x = (np.arange(64) + 0.5) / 64
    for a, b in zip(ax, (1, 2), strict=True):
        for grp, color in colors.items():
            sub = tables[(tables["board"] == b) & (tables["group"] == grp)]
            for j, row in enumerate(sub.itertuples()):
                a.plot(
                    x,
                    1e3 * phase.KAPPA_M * weight * row.table,
                    color=color,
                    lw=1,
                    alpha=0.8,
                    label=grp if j == 0 else None,
                )
        a.set(xlabel="phase [tap]", title=f"board {b} receiving")
    ax[0].set_ylabel(f"implied ANSWER term, weight {weight:g} [mm]")
    ax[0].legend(fontsize=7)
    fig.tight_layout()
    return fig


def three_occupancies(s: pd.DataFrame) -> plt.Figure:
    """Phase histograms of the three receptions, per receiving board: the same estimator, the same shape."""
    bins = phase.phase_bins(s)
    fig, ax = plt.subplots(1, 3, figsize=(17, 3.8), sharey=True)
    x = (np.arange(64) + 0.5) / 64
    for a, r in zip(ax, phase.RECEPTIONS, strict=True):
        rx = s[phase._RX[r][0]].to_numpy()
        for b in (1, 2):
            m = rx == b
            if m.sum() > 500:
                a.plot(
                    x,
                    phase.occupancy(bins[f"ph_{r}"].to_numpy()[m], 0),
                    color=BOARD_COLOR[b],
                    label=f"board {b} receiving ({m.sum():,})",
                )
        a.axhline(1, color=plots.MUTED, lw=0.8)
        note = (
            "fp_index mod 64"
            if r == "answer"
            else ("(−da) mod 64, up to a constant" if r == "poll" else "rb mod 64, up to a constant")
        )
        a.set(xlabel=f"{r} phase [{note}]", title=f"{r} reception")
        a.legend(fontsize=7)
    ax[0].set_ylabel("share of exchanges (1 = uniform)")
    fig.tight_layout()
    return fig


# ------------------------------------------------------------------------ 4. three receptions


def locks(s: pd.DataFrame, true_distance_m: float) -> plt.Figure:
    """The phases of an exchange are tied together: joint histogram, and 2 ToF from the intervals."""
    g = s[s["initiator"] == s["initiator"].iloc[0]]
    bins = phase.phase_bins(g)
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    h = np.zeros((64, 64))
    np.add.at(h, (bins["ph_poll"].to_numpy(), bins["ph_answer"].to_numpy()), 1)
    _heat(ax[0], h, extent=(0, 64, 0, 64), cmap="viridis")
    ax[0].set(
        xlabel="ANSWER phase (fp_index mod 64)",
        ylabel="POLL phase decoded from da, (−da) mod 64",
        title="the responder's phase follows the initiator's",
    )
    res = phase.lock_residual(s)
    for ini, gi in s.groupby("initiator", observed=True):
        for _, gb in gi.groupby("batch", observed=True):
            v = (res.loc[gb.index, "two_tof_ap"] % 64).to_numpy()
            ax[1].hist(
                v, np.arange(0, 65, 2), density=True, histtype="step", color=BOARD_COLOR[ini], alpha=0.8
            )
    ax[1].axvline(
        phase.two_tof_dtu(true_distance_m) % 64,
        color=plots.INK,
        ls="--",
        label=f"2 ToF at {true_distance_m:.2f} m (mod 64)",
    )
    ax[1].set(
        xlabel="(ra − da − e·da) mod 64 [DTU]",
        ylabel="density",
        title="the same number in every batch, both boards (one line each)",
    )
    ax[1].legend()
    # unit level: observed (ra - da) mod 64 vs the prediction 2 ToF + e da
    rows = []
    for _, gu in s.groupby("unit", observed=True):
        obs, _ = phase.circular_mean(phase.phase_sum(gu))
        e, da = gu["clock_ppm"].mean() * 1e-6, gu["da_dtu"].mean()
        pred = (phase.two_tof_dtu(true_distance_m) + e * da) / 64 % 1
        rows.append((gu["initiator"].iloc[0], obs, pred))
    for ini in sorted({r[0] for r in rows}):
        pts = np.array([(o, p) for i, o, p in rows if i == ini])
        wrapped = pts[:, 1] + (
            (pts[:, 0] - pts[:, 1] + 0.5) % 1.0 - 0.5
        )  # observed, on the branch next to the prediction
        ax[2].plot(
            pts[:, 1], wrapped, "o", ms=3, alpha=0.6, color=BOARD_COLOR[ini], label=f"{ini} initiating"
        )
    ax[2].plot([0, 1], [0, 1], color=plots.MUTED, lw=0.8)
    ax[2].set(
        xlabel="predicted (2 ToF + e·da) mod 64 [cycles]",
        ylabel="observed (ra − da) mod 64 [cycles]",
        title="one point per unit: the lock is 2 ToF + crystal offset × da",
    )
    ax[2].legend()
    fig.tight_layout()
    return fig


def composite(groups: Mapping[str, pd.DataFrame], model: phase.PixelLock) -> plt.Figure:
    """The three per-reception model terms against the ANSWER phase, their sum, and the measured curve."""
    fig, ax = plt.subplots(1, len(groups), figsize=(7 * len(groups), 4), sharey=True, squeeze=False)
    colors = (B1, B2, plots.PALETTE[3])
    for a, (title, g) in zip(ax[0], groups.items(), strict=True):
        x = g["fp_phase"].to_numpy()

        def curve(v, x=x):
            c = phase.binned_mean(x, v - np.nanmean(v), 32)
            return c["x"], 1e3 * c["mean"]

        for r, color in zip(phase.RECEPTIONS, colors, strict=True):
            a.plot(*curve(model.terms(g)[r]), color=color, label=f"{r} reception")
        a.plot(*curve(model.term_m(g)), color=GOOD, lw=2.5, label="sum of the three (model)")
        a.plot(*curve(g["err_m"].to_numpy()), "o", color=plots.INK, ms=3, label="measured")
        a.axhline(0, color=plots.MUTED, lw=0.6)
        a.set(xlabel="ANSWER phase [tap]", title=title)
    ax[0, 0].set_ylabel("mean contribution to the range error [mm]")
    ax[0, 0].legend(fontsize=8)
    fig.tight_layout()
    return fig


def lock_map(s: pd.DataFrame, model: phase.PixelLock, nb: int = 16) -> plt.Figure:
    """Mean error against (ANSWER phase, slow lock position C): data next to the three-reception model."""
    g = s[s["initiator"] == "b1"]
    c = phase.smooth_circular(g, phase.phase_sum(g)).to_numpy()
    ok = np.isfinite(c)
    g, c = g[ok], c[ok]
    term = model.term_m(g)
    px, py = (
        np.minimum((g["fp_phase"].to_numpy() * nb).astype(int), nb - 1),
        np.minimum((c * nb).astype(int), nb - 1),
    )
    n = np.zeros((nb, nb))
    np.add.at(n, (py, px), 1)

    def grid(v):
        m = np.zeros((nb, nb))
        np.add.at(m, (py, px), v)
        return np.where(n > 40, 1e3 * m / np.maximum(n, 1), np.nan)

    d, m = grid(g["err_m"].to_numpy()), grid(term)
    d -= np.nanmean(d)
    m -= np.nanmean(m)
    lim = 30
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    for a, v, t in ((ax[0], d, "measured mean error [mm]"), (ax[1], m, "three-reception model [mm]")):
        im = a.imshow(
            v, origin="lower", extent=(0, 1, 0, 1), aspect="auto", cmap="RdBu_r", vmin=-lim, vmax=lim
        )
        a.set(
            xlabel="ANSWER phase [tap]",
            ylabel="lock position C = (ra − da) mod 64, smoothed [cycles]",
            title=t,
        )
        plt.colorbar(im, ax=a)
    ax[2].plot(m.ravel(), d.ravel(), "o", ms=4, color=B1)
    ax[2].plot([-lim, lim], [-lim, lim], color=plots.MUTED, lw=0.8)
    ok2 = np.isfinite(d.ravel()) & np.isfinite(m.ravel())
    r = np.corrcoef(d.ravel()[ok2], m.ravel()[ok2])[0, 1]
    ax[2].set(xlabel="model [mm]", ylabel="measured [mm]", title=f"cell by cell (r = {r:.2f})")
    fig.tight_layout()
    return fig


def amplitude_scan(
    s: pd.DataFrame,
    model: phase.PixelLock,
    ppm_grid: np.ndarray,
    dist_grid_m: np.ndarray,
    observed: pd.DataFrame,
) -> plt.Figure:
    """Apparent peak-to-peak of the ANSWER-phase curve vs crystal offset and vs distance, model + data."""
    g = s[(s["initiator"] == "b1") & (s["swap_mode"] == "off")]
    bins = phase.phase_bins(g)
    ref_ppm = float(g["clock_ppm"].median())
    ph = g["fp_phase"].to_numpy()
    ans = phase.KAPPA_M * g["w_ans_rx"].to_numpy() * model.tables[(1, "answer")][bins["ph_answer"].to_numpy()]
    fig, ax = plt.subplots(1, 2, figsize=(14, 4))
    p2p = lambda t: 1e3 * phase.curve_p2p(ph, t)  # noqa: E731
    ax[0].plot(
        ppm_grid,
        [p2p(phase.lock_scan(g, model, dppm=p - ref_ppm, bins=bins)) for p in ppm_grid],
        color=GOOD,
        label="model, three receptions",
    )
    ax[0].axhline(p2p(ans), color=B2, ls="--", label="model, ANSWER reception alone")
    if len(observed):
        ax[0].plot(
            observed["ppm"], observed["p2p_mm"], "o", color=plots.INK, label="measured (board 1 initiating)"
        )
    ax[0].set(
        xlabel="crystal offset clock_ppm",
        ylabel="peak-to-peak of the apparent curve [mm]",
        title="amplitude oscillates with the crystal offset (period 64 DTU / da ≈ 0.77 ppm)",
    )
    ax[0].legend(fontsize=8)
    ax[1].plot(
        100 * dist_grid_m,
        [p2p(phase.lock_scan(g, model, dd_m=d)) for d in dist_grid_m],
        color=GOOD,
        label="model, three receptions",
    )
    ax[1].axhline(p2p(ans), color=B2, ls="--", label="ANSWER reception alone")
    ax[1].set(
        xlabel="change of distance [cm]",
        ylabel="peak-to-peak of the apparent curve [mm]",
        title="prediction for the distance sweep: period c·tap/2 ≈ 15 cm",
    )
    ax[1].legend(fontsize=8)
    fig.tight_layout()
    return fig


def amplitude_scatter(rows: pd.DataFrame) -> plt.Figure:
    """Measured vs predicted peak-to-peak of the apparent curve per (batch, board)."""
    fig, ax = plt.subplots(1, 2, figsize=(12, 4.6), sharex=True, sharey=True)
    lim = float(max(rows[["measured_mm", "answer_only_mm", "three_mm"]].max()) * 1.1)
    for a, col, title in (
        (ax[0], "answer_only_mm", "ANSWER reception alone"),
        (ax[1], "three_mm", "all three receptions"),
    ):
        for grp, g in rows.groupby("group"):
            a.plot(
                g[col],
                g["measured_mm"],
                "o",
                color={"main": GOOD, "check": plots.MUTED}.get(grp, B2),
                label=grp,
            )
        a.plot([0, lim], [0, lim], color=plots.MUTED, lw=0.8)
        r = np.corrcoef(rows[col], rows["measured_mm"])[0, 1]
        a.set(xlabel="predicted peak-to-peak [mm]", title=f"{title} (r = {r:.2f})")
    ax[0].set_ylabel("measured peak-to-peak of the curve [mm]")
    ax[0].legend(fontsize=8)
    fig.tight_layout()
    return fig


# -------------------------------------------------------------------------------- 5. correcting


def ladder(table: pd.DataFrame, raw: Mapping[str, float]) -> plt.Figure:
    """Residual σ of each correction (rows) for each dataset (columns of ``table``), raw σ as a line."""
    fig, ax = plt.subplots(figsize=(11, 0.55 * len(table) + 1.6))
    y = np.arange(len(table))[::-1]
    h = 0.8 / table.shape[1]
    for j, col in enumerate(table.columns):
        ax.barh(
            y + (j - (table.shape[1] - 1) / 2) * h,
            1e3 * table[col],
            height=h * 0.9,
            color=plots.PALETTE[j],
            label=f"{col} (raw {1e3 * raw[col]:.1f} mm)",
        )
        ax.axvline(1e3 * raw[col], color=plots.PALETTE[j], ls=":", lw=1)
    ax.set_yticks(y, table.index, fontsize=8)
    ax.set(xlabel="residual σ inside a batch [mm]", title="what each correction leaves")
    ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1.01, 1.0))
    fig.tight_layout()
    return fig


def learning_curve(
    sizes: Sequence[int], sigma_mm: Sequence[float], raw_mm: float, own_mm: float
) -> plt.Figure:
    """Residual σ of the causal running-histogram correction against the history it may use."""
    fig, ax = plt.subplots(figsize=(7, 3.8))
    ax.semilogx(sizes, sigma_mm, "o-", color=GOOD, label="causal: histogram of the last N exchanges")
    ax.axhline(raw_mm, color=plots.MUTED, ls=":", label="no correction")
    ax.axhline(own_mm, color=B2, ls="--", label="histogram of the whole batch (not causal)")
    ax.set(xlabel="N exchanges in the running histogram (40 Hz: N / 40 s)", ylabel="residual σ [mm]")
    ax.legend(fontsize=8)
    fig.tight_layout()
    return fig


def residual_structure(s: pd.DataFrame, raw: str, corrected: str) -> plt.Figure:
    """σ per ANSWER-phase bin, mean error per bin, and the ACF of the no-jitter units, before and after."""
    fig, ax = plt.subplots(1, 3, figsize=(17, 4))
    g = s[s["initiator"] == "b1"]
    for col, color, lab in ((raw, plots.MUTED, "raw"), (corrected, GOOD, "pixel-lock corrected")):
        b = ns.binned_stats(g, "fp_phase", col, 32)
        ax[0].plot(b["x"], 1e3 * b["std"], color=color, label=lab)
        ax[1].plot(b["x"], 1e3 * (b["mean"] - b["mean"].mean()), color=color, label=lab)
    ax[0].set(
        xlabel="ANSWER phase [tap]", ylabel="σ in the bin [mm]", title="the phase dependence of σ goes away"
    )
    ax[1].set(xlabel="ANSWER phase [tap]", ylabel="mean error [mm]", title="and so does the curve")
    ax[0].legend()
    nj = s[s["jitter_ms"] == 0]
    if len(nj):
        for col, color, lab in ((raw, plots.MUTED, "raw"), (corrected, GOOD, "corrected")):
            units = [x[col].to_numpy() for _, x in nj.groupby("unit", observed=True)]
            m, se, lim = ns.mean_acf(units, 10)
            ax[2].plot(range(1, 11), m[1:], "o-", ms=3, color=color, label=lab)
        ax[2].axhspan(-lim, lim, color=plots.GRID, alpha=0.6, lw=0)
        ax[2].axhline(0, color=plots.MUTED, lw=0.6)
        ax[2].set(
            xlabel="lag [exchanges]",
            ylabel="autocorrelation",
            title="fixed-period (no jitter) units: the structure is gone",
        )
        ax[2].legend()
    fig.tight_layout()
    return fig


# ------------------------------------------------------------------------------- 6. beyond phase


def shape_arch(s: pd.DataFrame) -> plt.Figure:
    """The first-path amplitudes trace an arch ordered by the phase; the error varies along and across it."""
    g = s[s["initiator"] == "b1"]
    x, y = np.log(g["ipatov_f2"] / g["ipatov_f1"]), np.log(g["ipatov_f3"] / g["ipatov_f2"])
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    sc = ax[0].scatter(x[::10], y[::10], c=g["fp_phase"].to_numpy()[::10], s=3, cmap="twilight")
    plt.colorbar(sc, ax=ax[0], label="fp_phase")
    ax[0].set(
        xlabel="log F2/F1", ylabel="log F3/F2", title="leading-edge shape: one arch, ordered by the phase"
    )
    sc = ax[1].scatter(
        x[::10], y[::10], c=1e3 * g["err_m"].to_numpy()[::10], s=3, cmap="RdBu_r", vmin=-50, vmax=50
    )
    plt.colorbar(sc, ax=ax[1], label="error [mm]")
    ax[1].set(xlabel="log F2/F1", ylabel="log F3/F2", title="the error changes along the arch and across it")
    sc = ax[2].scatter(
        g["fp_phase"].to_numpy()[::10],
        1e3 * g["err_m"].to_numpy()[::10],
        c=x.to_numpy()[::10],
        s=3,
        cmap="coolwarm",
        vmin=-0.6,
        vmax=0.8,
    )
    plt.colorbar(sc, ax=ax[2], label="log F2/F1")
    ax[2].set(
        xlabel="fp_phase [tap]", ylabel="error [mm]", title="at the same phase, the shape tells the error"
    )
    fig.tight_layout()
    return fig


def info_bars(table: pd.Series, flag: Sequence[str] = ()) -> plt.Figure:
    """Held-out σ (mm) of each feature set, flagged bars = not deployable."""
    fig, ax = plt.subplots(figsize=(10, 0.5 * len(table) + 1.4))
    y = np.arange(len(table))[::-1]
    ax.barh(y, 1e3 * table.to_numpy(), color=[plots.PALETTE[7] if i in flag else GOOD for i in table.index])
    ax.set_yticks(y, table.index, fontsize=8)
    ax.set(xlabel="held-out residual σ [mm] (leave one batch out)")
    for yy, v in zip(y, table.to_numpy(), strict=True):
        ax.text(1e3 * v + 0.2, yy, f"{1e3 * v:.1f}", va="center", fontsize=8)
    fig.tight_layout()
    return fig
