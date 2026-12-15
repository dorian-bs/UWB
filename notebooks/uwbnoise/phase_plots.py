"""Figures of notebook 03a (first-path phase and leading-edge shape). Each function returns its figure.

Colours: board 1 = first palette colour, board 2 = second; receptions have their own three; grey = uncorrected
or reference, green = corrected.
"""

from __future__ import annotations

from collections.abc import Mapping

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from . import models, phase, plots

B1, B2, GOOD = plots.PALETTE[0], plots.PALETTE[1], plots.PALETTE[2]
BOARD_COLOR = {"b1": B1, "b2": B2, 1: B1, 2: B2}
REC_COLOR = dict(zip(phase.RECEPTIONS, (plots.PALETTE[6], plots.PALETTE[3], plots.PALETTE[4]), strict=True))
REC_STYLE = dict(zip(phase.RECEPTIONS, ("-", "--", ":"), strict=True))
X64 = (np.arange(64) + 0.5) / 64


def _within(s: pd.DataFrame, col: str) -> np.ndarray:
    """``col`` minus its batch mean (the offset of a batch is not what is analysed here)."""
    return (s[col] - s.groupby("batch", observed=True)[col].transform("mean")).to_numpy()


# ------------------------------------------------------------------------------- 1. the logged phases


def timestamp_offsets(s: pd.DataFrame) -> plt.Figure:
    """Timestamp sub-tap part minus logged phase, per reception and receiving board: a constant plus steps."""
    bins, ts = phase.phase_bins(s), phase.timestamp_phases(s)
    fig, ax = plt.subplots(1, 3, figsize=(17, 3.6), sharey=True)
    for a, r in zip(ax, phase.RECEPTIONS, strict=True):
        rx = s[phase._RX[r][0]].to_numpy()
        off = (ts[f"ts_{r}"] - bins[f"ph_{r}"]).to_numpy() % 64
        for b in (1, 2):
            v, n = np.unique(off[rx == b], return_counts=True)
            a.bar(
                v + (b - 1.5) * 1.4,
                n / n.sum(),
                width=1.4,
                color=BOARD_COLOR[b],
                label=f"board {b} receiving",
            )
        a.set(xlabel="timestamp phase − logged phase [DTU]", title=f"{r} reception")
    ax[0].set_ylabel("share of exchanges")
    ax[0].legend()
    fig.tight_layout()
    return fig


# ------------------------------------------------------------------------------------ 2. pixel locking


def pixel_locking(s: pd.DataFrame, supervised: models.ReceiverPhaseModel, by: str) -> plt.Figure:
    """Phase histograms, the bias they imply against the supervised curve, tables per configuration."""
    bins = phase.phase_bins(s)
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    tables = {}
    for b in (1, 2):
        per = []
        for r in phase.RECEPTIONS:
            ph = bins[f"ph_{r}"].to_numpy()[s[phase._RX[r][0]].to_numpy() == b]
            per.append(ph)
            ax[0].plot(
                X64,
                phase.occupancy(ph, 0),
                REC_STYLE[r],
                color=BOARD_COLOR[b],
                lw=1.2,
                label=f"board {b}, {r}",
            )
        tables[b] = phase.implied_bias_taps(np.concatenate(per))
    ax[0].axhline(1, color=plots.MUTED, lw=0.8)
    ax[0].set(
        xlabel="logged phase [tap]",
        ylabel="share of receptions (1 = uniform)",
        title="not uniform, the same for the three receptions of a board",
    )
    ax[0].legend(fontsize=6, ncol=2)
    for b in (1, 2):
        implied = 1e3 * phase.KAPPA_M * tables[b]
        curve = 1e3 * supervised.curve(b, X64)
        curve -= curve.mean()
        slope = float(curve @ implied / (implied @ implied))
        r = np.corrcoef(curve, implied)[0, 1]
        ax[1].plot(X64, implied, color=BOARD_COLOR[b], label=f"board {b}: from the histogram")
        ax[1].plot(
            X64,
            curve,
            "o",
            ms=3,
            color=BOARD_COLOR[b],
            alpha=0.7,
            label=f"board {b}: fitted to the errors (r = {r:.2f}, ×{slope:.2f})",
        )
    ax[1].set(
        xlabel="logged phase [tap]",
        ylabel="timestamp bias at weight 1 [mm]",
        title="implied by the histogram vs fitted to the errors",
    )
    ax[1].legend(fontsize=7)
    for b in (1, 2):
        for j, (_, g) in enumerate(s.groupby(by, observed=True)):
            gb = phase.phase_bins(g)
            ph = np.concatenate(
                [gb[f"ph_{r}"].to_numpy()[g[phase._RX[r][0]].to_numpy() == b] for r in phase.RECEPTIONS]
            )
            ax[2].plot(
                X64,
                1e3 * phase.KAPPA_M * phase.implied_bias_taps(ph),
                color=BOARD_COLOR[b],
                lw=0.9,
                alpha=0.6,
                label=f"board {b}" if j == 0 else None,
            )
    ax[2].set(xlabel="logged phase [tap]", title="tables of the nine configurations")
    ax[2].legend()
    fig.tight_layout()
    return fig


def locks(s: pd.DataFrame, true_distance_m: float) -> plt.Figure:
    """The phases of an exchange are tied together: joint histogram, and 2 ToF from the intervals."""
    g = s[s["initiator"] == s["initiator"].iloc[0]]
    bins = phase.phase_bins(g)
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    h = np.zeros((64, 64))
    np.add.at(h, (bins["ph_poll"].to_numpy(), bins["ph_answer"].to_numpy()), 1)
    ax[0].imshow(np.log10(h + 1), origin="lower", extent=(0, 64, 0, 64), aspect="auto", cmap="viridis")
    ax[0].set(
        xlabel="ANSWER phase (logged)",
        ylabel="POLL phase (logged)",
        title=f"the responder's phase follows the initiator's ({g['initiator'].iloc[0]} initiating)",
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
    rows = []
    for _, gu in s.groupby("unit", observed=True):
        obs, _ = phase.circular_mean(phase.phase_sum(gu))
        e, da = gu["clock_ppm"].mean() * 1e-6, gu["da_dtu"].mean()
        rows.append((gu["initiator"].iloc[0], obs, (phase.two_tof_dtu(true_distance_m) + e * da) / 64 % 1))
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
        title="one point per run: the lock is 2 ToF + crystal offset × da",
    )
    ax[2].legend()
    fig.tight_layout()
    return fig


# ------------------------------------------------------------------------------------ 3. the edge shape


def edge_anatomy(s: pd.DataFrame, term_col: str) -> plt.Figure:
    """Error against the first-path gap (three receptions), the shape arch, and the held-out prediction."""
    feats = phase.edge_features(s)
    err = 1e3 * _within(s, "err_m")
    fig, ax = plt.subplots(1, 3, figsize=(17, 4.2))
    for r in phase.RECEPTIONS:
        q = pd.qcut(feats[f"{r}_gap"], 12, duplicates="drop")
        m = pd.Series(err, index=feats.index).groupby(q, observed=True).mean()
        x = feats[f"{r}_gap"].groupby(q, observed=True).median()
        ax[0].plot(x.to_numpy(), m.to_numpy(), "o-", ms=4, color=REC_COLOR[r], label=f"{r} reception")
    ax[0].axhline(0, color=plots.MUTED, lw=0.6)
    ax[0].set(
        xlabel="first-path gap fp_gap_db of the reception [dB] (quantile bins)",
        ylabel="mean error [mm]",
        title="error against the gap of each reception",
    )
    ax[0].legend()
    k = slice(None, None, 10)
    sc = ax[1].scatter(
        feats["answer_x"][k], feats["answer_y"][k], c=err[k], s=3, cmap="RdBu_r", vmin=-50, vmax=50
    )
    plt.colorbar(sc, ax=ax[1], label="error [mm]")
    ax[1].set(xlabel="log F2/F1", ylabel="log F3/F2", title="ANSWER edge shape, coloured by the error")
    pred = 1e3 * _within(s, term_col)
    hb = ax[2].hexbin(pred, err, gridsize=60, extent=(-60, 60, -90, 90), bins="log", cmap="Greys", mincnt=1)
    plt.colorbar(hb, ax=ax[2], label="exchanges (log)")
    ax[2].plot([-60, 60], [-60, 60], color=GOOD, lw=1.2, label="measured = predicted")
    ax[2].set(
        xlabel="predicted from the three edges, other batches [mm]",
        ylabel="measured error [mm]",
        title=f"held out by batch (r = {np.corrcoef(pred, err)[0, 1]:.2f})",
    )
    ax[2].legend(loc="upper left")
    fig.tight_layout()
    return fig


# ------------------------------------------------------------------------------------ 4. correcting


def sigma_bars(table: pd.Series) -> plt.Figure:
    """Residual σ (mm) of each correction, the first row (no correction) in grey."""
    fig, ax = plt.subplots(figsize=(10, 0.5 * len(table) + 1.4))
    y = np.arange(len(table))[::-1]
    ax.barh(y, 1e3 * table.to_numpy(), color=[plots.MUTED] + [GOOD] * (len(table) - 1))
    ax.set_yticks(y, table.index, fontsize=8)
    ax.set(xlabel="residual σ inside a batch [mm]")
    for yy, v in zip(y, table.to_numpy(), strict=True):
        ax.text(1e3 * v + 0.2, yy, f"{1e3 * v:.1f}", va="center", fontsize=8)
    fig.tight_layout()
    return fig


def config_grid(s: pd.DataFrame, cols: Mapping[str, str]) -> plt.Figure:
    """Residual σ (mm) per preamble length (rows) and TX power (columns), one panel per error column."""
    pre, pw = sorted(s["preamble"].unique()), sorted(s["tx_power_db"].unique())
    cell = {
        c: np.array(
            [
                [1e3 * phase.pooled_sigma(s[(s.preamble == p) & (s.tx_power_db == w)], c) for w in pw]
                for p in pre
            ]
        )
        for c in cols.values()
    }
    lo, hi = min(v.min() for v in cell.values()), max(v.max() for v in cell.values())
    fig, ax = plt.subplots(1, len(cols), figsize=(4.6 * len(cols), 3.4), sharey=True)
    for a, (title, c) in zip(np.atleast_1d(ax), cols.items(), strict=True):
        a.imshow(cell[c], cmap="Blues", vmin=lo, vmax=hi * 1.15)
        for i in range(len(pre)):
            for j in range(len(pw)):
                a.text(
                    j,
                    i,
                    f"{cell[c][i, j]:.1f}",
                    ha="center",
                    va="center",
                    fontsize=9,
                    color="white" if cell[c][i, j] > (lo + hi) / 2 else plots.INK,
                )
        a.set(
            xticks=range(len(pw)),
            xticklabels=[f"{w:g} dB" for w in pw],
            title=title,
            xlabel="TX power preset",
        )
        a.grid(False)
    np.atleast_1d(ax)[0].set(yticks=range(len(pre)), yticklabels=[f"preamble {p}" for p in pre])
    fig.tight_layout()
    return fig
