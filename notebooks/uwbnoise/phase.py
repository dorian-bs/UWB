"""The first-path error of a DW3000 reception: sub-tap phase (pixel locking) and leading-edge shape.

A DS-TWR range is made of three timestamped receptions: the ANSWER at the initiator, the POLL and the
FINAL at the responder. Record v3 logs the CIA diagnostics of all three (``ipatov_*``, ``pl_*``, ``fn_*``:
first-path index, three first-path amplitudes F1-F3, accumulated symbols, power), so everything here is
computed per reception and combined with the DS-TWR range weights ``w`` (``physics.rx_timestamp_weights``):
a timestamp error ``b`` (taps) on a reception moves the range by ``c * tap * w * b`` (``KAPPA_M * w * b``).

Two observable causes of that timestamp error are handled:

1. **The phase.** ``fp_index mod 64`` is the position of the leading edge between two CIR taps (1/64 tap =
   1 DTU). If the estimator snaps positions towards some sub-tap values, the true position (uniform over a
   run: the two crystals beat against each other) is mapped onto a non-uniform histogram of the phase, and
   ``P - CDF(P)`` *is* the timestamp bias at ``P``. It needs no ground truth, and it is the same table for
   every reception a board makes (``PixelLock``). The phases of one exchange are not independent: the
   DS-TWR intervals lock POLL and FINAL to the ANSWER (``lock_residual``).
2. **The shape.** F1-F3, the amplitudes of the three CIR samples at the detected edge, and the gap between
   the total and the first-path level tell how well the window is centred on the pulse and how much the
   channel adds behind it. One function of those per receiving board, summed over the three receptions with
   their weights, is the supervised correction ``EdgeModel``.

Raw data is never modified: terms and corrected errors are new columns.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from itertools import combinations_with_replacement

import numpy as np
import pandas as pd

from . import physics

TAP_DTU = physics.FP_INDEX_SCALE  # DTU per CIR tap: the phase has 64 bins
KAPPA_M = physics.C_AIR_M_S * physics.CIR_TAP_S  # metres of range per tap of timestamp error at weight 1
RECEPTIONS = ("answer", "poll", "final")
# reception -> (column of the receiving board, column of its range weight)
_RX = {"answer": ("board", "w_ans_rx"), "poll": ("peer", "w_poll_rx"), "final": ("peer", "w_final_rx")}
# reception -> (prefix of its first-path amplitude columns, column of its first-path gap)
_EDGE = {
    "answer": ("ipatov_f", "fp_gap_db"),
    "poll": ("pl_f", "pl_fp_gap_db"),
    "final": ("fn_f", "fn_fp_gap_db"),
}
_FP_INDEX = {"answer": "ipatov_fp_index", "poll": "pl_fp_index", "final": "fn_fp_index"}
EDGE_CLIP = (
    4.0  # standardised features are clipped to ±EDGE_CLIP so that a polynomial cannot explode on an outlier
)


# ------------------------------------------------------------------------------------ the three phases


def phase_bins(s: pd.DataFrame) -> pd.DataFrame:
    """Integer phase (0..63, 1 DTU = 1/64 tap) of the ANSWER, POLL and FINAL receptions of every exchange."""
    cols = [_FP_INDEX[r] for r in RECEPTIONS]
    if s[cols].isna().any().any():
        raise ValueError("rows without the fp_index of all three receptions (records before v3)")
    return pd.DataFrame(
        {f"ph_{r}": np.rint(s[_FP_INDEX[r]].to_numpy(float)).astype(np.int64) % TAP_DTU for r in RECEPTIONS},
        index=s.index,
    )


def timestamp_phases(s: pd.DataFrame) -> pd.DataFrame:
    """Sub-tap part of the three reception timestamps, read from the logged intervals (DTU, 0..63).

    ``ra mod 64`` (ANSWER), ``(-da) mod 64`` (POLL) and ``rb mod 64`` (FINAL): the transmit times lie on a
    coarse grid, so each interval carries the sub-tap part of one reception timestamp plus a constant per
    board. Next to the logged phase it differs by that constant and by the clock-offset compensation the
    receiver adds to the timestamp (steps of 8 DTU).
    """
    d = {"answer": s["ra_dtu"], "poll": -s["da_dtu"], "final": s["rb_dtu"]}
    return pd.DataFrame(
        {f"ts_{r}": np.rint(d[r].to_numpy(float)).astype(np.int64) % TAP_DTU for r in RECEPTIONS},
        index=s.index,
    )


def phase_sum(s: pd.DataFrame, a: str = "ra_dtu", b: str = "da_dtu") -> np.ndarray:
    """``(a - b) mod 64`` in cycles: the sum of two reception phases plus a constant.

    ``ra - da = 2 ToF + (clock offset) x da`` up to timestamp noise, so this is ``2 ToF + e da`` modulo
    one tap: the quantity that locks the POLL phase to the ANSWER phase.
    """
    d = np.rint(s[a].to_numpy(float)) - np.rint(s[b].to_numpy(float))
    return (d % TAP_DTU) / TAP_DTU


def circular_mean(cycles: np.ndarray) -> tuple[float, float]:
    """Mean direction (cycles in [0, 1)) and resultant length (1 = all equal, 0 = uniform)."""
    z = np.exp(2j * np.pi * np.asarray(cycles, float)).mean()
    return float(np.angle(z) / (2 * np.pi) % 1), float(abs(z))


def lock_residual(s: pd.DataFrame) -> pd.DataFrame:
    """The two combinations of intervals that equal ``2 ToF`` (DTU, modulo one tap) up to timestamp noise.

    ``ra - da = 2 ToF + e da`` and ``rb - db = 2 ToF - e db`` with ``e`` the crystal offset
    (``clock_ppm``): removing the clock term leaves the same number twice, whatever the direction, batch
    or session. Each is also the *sum of two reception phases* (ANSWER + POLL, ANSWER + FINAL), which
    is why the three phases of an exchange are not independent.
    """
    ra, rb, da, db = (np.rint(s[c].to_numpy(float)) for c in ("ra_dtu", "rb_dtu", "da_dtu", "db_dtu"))
    e = s["clock_ppm"].to_numpy(float) * 1e-6
    return pd.DataFrame({"two_tof_ap": ra - da - e * da, "two_tof_af": rb - db + e * db}, index=s.index)


def two_tof_dtu(distance_m: float) -> float:
    """``2 ToF`` in DTU for a distance in metres."""
    return 2 * distance_m / physics.C_AIR_M_S / physics.DTU_S


# ------------------------------------------------------------------------------------- equalisation


def occupancy(bins: np.ndarray, smooth: int = 1) -> np.ndarray:
    """Share of samples per phase bin (uniform = 1), circularly smoothed over 2*smooth+1 bins."""
    h = np.bincount(np.asarray(bins, int) % TAP_DTU, minlength=TAP_DTU).astype(float)
    h /= h.sum()
    if smooth:
        k = np.ones(2 * smooth + 1) / (2 * smooth + 1)
        h = np.convolve(np.r_[h[-smooth:], h, h[:smooth]], k, mode="valid")
    return h * TAP_DTU


def implied_bias_taps(bins: np.ndarray, smooth: int = 1) -> np.ndarray:
    """Timestamp bias (taps) per phase bin implied by the phase histogram, zero mean over the samples.

    ``P - F(P)`` with ``F`` the empirical CDF (the position that would make the phase uniform). Shifting the
    origin of ``P`` only adds a constant to the table.
    """
    h = occupancy(bins, smooth) / TAP_DTU
    cdf = np.cumsum(h) - h / 2
    b = (np.arange(TAP_DTU) + 0.5) / TAP_DTU - cdf
    return b - float((h * b).sum())


class PixelLock:
    """One implied-bias table per receiving board, turned into a range term per exchange.

    The table of a board is built from the phases of *all* the receptions it makes (``receptions``): the
    three receptions of a board have the same table, so pooling them triples the data. ``fit`` only uses the
    phases (no ground truth). ``terms`` gives the metres each reception adds to the range,
    ``KAPPA_M * w * table[phase]``; the corrected error is ``err_m - term_m``. Rows whose board has no table
    (never seen when fitting) get NaN.
    """

    def __init__(self, receptions: Sequence[str] = RECEPTIONS, smooth: int = 1) -> None:
        self.receptions, self.smooth = tuple(receptions), smooth
        self.tables: dict[int, np.ndarray] = {}

    def fit(self, s: pd.DataFrame, bins: pd.DataFrame | None = None) -> PixelLock:
        bins = phase_bins(s) if bins is None else bins
        rx = {r: s[_RX[r][0]].to_numpy() for r in self.receptions}
        boards = np.unique(np.concatenate(list(rx.values())))
        self.tables = {}
        for b in boards:
            ph = np.concatenate([bins[f"ph_{r}"].to_numpy()[rx[r] == b] for r in self.receptions])
            self.tables[int(b)] = implied_bias_taps(ph, self.smooth)
        return self

    def terms(self, s: pd.DataFrame, bins: pd.DataFrame | None = None) -> dict[str, np.ndarray]:
        bins = phase_bins(s) if bins is None else bins
        out = {}
        for r in self.receptions:
            rx, w = s[_RX[r][0]].to_numpy(), s[_RX[r][1]].to_numpy(float)
            ph = bins[f"ph_{r}"].to_numpy()
            term = np.full(len(s), np.nan)
            for b, table in self.tables.items():
                m = rx == b
                term[m] = KAPPA_M * w[m] * table[ph[m]]
            out[r] = term
        return out

    def term_m(self, s: pd.DataFrame, bins: pd.DataFrame | None = None) -> np.ndarray:
        return np.sum(list(self.terms(s, bins).values()), axis=0)

    def to_dict(self) -> dict:
        """What a live implementation stores: 64 bias values (taps) per receiving board."""
        return {
            "unit": "tap",
            "kappa_m_per_tap": KAPPA_M,
            "receptions": list(self.receptions),
            "tables": {f"b{b}": t.tolist() for b, t in sorted(self.tables.items())},
        }


def add_equalised(
    samples: pd.DataFrame,
    mode: str = "own",
    group: str = "batch",
    receptions: Sequence[str] = RECEPTIONS,
    suffix: str = "eq",
    smooth: int = 1,
) -> pd.DataFrame:
    """Add ``term_<suffix>_m`` and ``err_<suffix>_m = err_m - term``; tables come from phases only.

    ``mode="own"``: each group (default a batch) is equalised on its own histograms, which uses the group's
    own phases but never its errors. ``mode="other"``: tables are learnt on all *other* groups, the
    leave-one-group-out test of a stored table (a group whose board is unseen gets NaN).
    """
    bins = phase_bins(samples)
    labels = samples[group].astype(str).to_numpy()
    if mode == "other" and len(np.unique(labels)) < 2:
        raise ValueError("mode='other' needs at least two groups to learn the tables from the others")
    term = np.full(len(samples), np.nan)
    for g in np.unique(labels):
        test = labels == g
        train = test if mode == "own" else ~test
        model = PixelLock(receptions, smooth).fit(samples[train], bins[train])
        term[test] = model.term_m(samples[test], bins[test])
    samples[f"term_{suffix}_m"] = term
    samples[f"err_{suffix}_m"] = samples["err_m"] - term
    return samples


def scale_check(err: np.ndarray, term: np.ndarray) -> dict[str, float]:
    """Regress the error on the predicted term: ``scale`` should be ~1 if the table describes the real bias.

    ``var_removed`` is what subtracting the term with scale 1 does (negative = it adds error).
    """
    m = np.isfinite(err) & np.isfinite(term)
    e, t = err[m] - err[m].mean(), term[m] - term[m].mean()
    scale = float(e @ t / (t @ t))
    return {"scale": scale, "var_removed": float(1 - np.var(e - t) / np.var(e)), "n": int(m.sum())}


def toy_pixel_locking(
    bias_fn: Callable[[np.ndarray], np.ndarray], noise_taps: float = 0.0, n: int = 200_000, seed: int = 0
) -> dict[str, np.ndarray]:
    """Synthetic check of the equalisation with a known bias.

    The true sub-tap position ``tau`` is uniform. Receiver noise moves the position the estimator sees,
    ``u = tau + noise``, and the estimator reports ``P = u + bias(u)``. ``u`` stays uniform whatever the noise
    (and is independent of it), so the histogram of ``P`` still reveals ``bias`` exactly; the noise only adds
    a zero-mean scatter on top. Returns the phase grid, the true bias as a function of ``P``, the bias
    recovered from the histogram alone, and the scatter of ``P - tau``.
    """
    rng = np.random.default_rng(seed)
    tau = rng.random(n)
    u = (tau + rng.normal(0, noise_taps, n)) % 1.0
    est = (u + bias_fn(u)) % 1.0
    bins = np.minimum((est * TAP_DTU).astype(int), TAP_DTU - 1)
    centred = ((est - u + 0.5) % 1.0) - 0.5
    truth = pd.Series(centred).groupby(bins).mean().reindex(range(TAP_DTU)).to_numpy()
    seen = ((est - tau + 0.5) % 1.0) - 0.5
    return {
        "phase": (np.arange(TAP_DTU) + 0.5) / TAP_DTU,
        "truth": truth - np.nanmean(truth),
        "recovered": implied_bias_taps(bins, smooth=0),
        "scatter": float(seen.std()),
    }


# ------------------------------------------------------------------------------- the leading-edge shape


def edge_features(s: pd.DataFrame) -> pd.DataFrame:
    """Gain-independent shape of the leading edge of every reception: ``<reception>_x``, ``_y``, ``_gap``.

    ``x = log F2/F1`` and ``y = log F3/F2`` are the amplitude ratios of the three CIR samples at the detected
    edge (the receiver's gain step cancels), ``gap`` is ``fp_gap_db``, the total minus the first-path level.
    The detected index itself is not among them, so the features carry no timestamp.
    """
    out = {}
    for r in RECEPTIONS:
        prefix, gap = _EDGE[r]
        f1, f2, f3 = (s[f"{prefix}{i}"].to_numpy(float) for i in (1, 2, 3))
        with np.errstate(divide="ignore", invalid="ignore"):
            out[f"{r}_x"], out[f"{r}_y"] = np.log(f2 / f1), np.log(f3 / f2)
        out[f"{r}_gap"] = s[gap].to_numpy(float)
    return pd.DataFrame(out, index=s.index)


def _poly(z: np.ndarray, degree: int) -> np.ndarray:
    """All monomials of the columns of ``z`` of total degree 1..``degree``."""
    cols = [
        np.prod(z[:, list(c)], axis=1)
        for d in range(1, degree + 1)
        for c in combinations_with_replacement(range(z.shape[1]), d)
    ]
    return np.column_stack(cols)


class EdgeModel:
    """``err = offset[group] + sum_k w_k * g_{board_k}(edge_k)`` over the logged receptions.

    Each *receiving board* has one smooth function ``g`` of the leading-edge shape (``edge_features`` of the
    reception, polynomial of total degree ``degree``) shared by all its receptions; every reception
    contributes with its DS-TWR range weight ``w`` (0.50 ANSWER, 0.35 POLL, 0.15 FINAL). ``share=False`` fits
    one function per (board, reception) instead. Fitted by ridge least squares on the error minus its group
    mean (the offset of a batch is not a property of the receiver); ``term_m`` has no offset.

    Supervised: it needs errors, i.e. a static scene or known distances to learn from, but the stored
    coefficients apply to any exchange. Rows need finite features for the chosen receptions.
    """

    def __init__(
        self,
        degree: int = 3,
        receptions: Sequence[str] = RECEPTIONS,
        share: bool = True,
        ridge: float = 1e-8,
    ) -> None:
        self.degree, self.receptions, self.share, self.ridge = degree, tuple(receptions), share, ridge

    def _z(self, df: pd.DataFrame) -> dict[str, np.ndarray]:
        feats = edge_features(df)
        return {
            r: np.clip(
                (feats[[f"{r}_x", f"{r}_y", f"{r}_gap"]].to_numpy() - self.mu) / self.sd,
                -EDGE_CLIP,
                EDGE_CLIP,
            )
            for r in self.receptions
        }

    def _keys(self) -> list[tuple[int, str | None]]:
        return [(b, r) for b in self.boards for r in ([None] if self.share else self.receptions)]

    def _blocks(self, df: pd.DataFrame) -> dict[tuple[int, str | None], dict[str, np.ndarray]]:
        """Per function key, the design columns contributed by each reception (zeros when not applicable)."""
        poly = {r: _poly(z, self.degree) for r, z in self._z(df).items()}
        out = {}
        for board, only in self._keys():
            per = {}
            for r in self.receptions:
                on = (df[_RX[r][0]].to_numpy() == board) * df[_RX[r][1]].to_numpy(float)
                per[r] = poly[r] * (on * (only in (None, r)))[:, None]
            out[(board, only)] = per
        return out

    def fit(self, train: pd.DataFrame, group: str = "batch") -> EdgeModel:
        feats = edge_features(train)
        pooled = np.vstack([feats[[f"{r}_x", f"{r}_y", f"{r}_gap"]].to_numpy() for r in self.receptions])
        self.mu, self.sd = pooled.mean(axis=0), pooled.std(axis=0)
        self.boards = sorted(set(train["board"]) | set(train["peer"]))
        x = np.column_stack([sum(per.values()) for per in self._blocks(train).values()])
        labels = train[group].astype(str).to_numpy()
        x = x - pd.DataFrame(x).groupby(labels).transform("mean").to_numpy()  # within-group, like the error
        y = train["err_m"].to_numpy(float)
        y = y - pd.Series(y).groupby(labels).transform("mean").to_numpy()
        self.beta = np.linalg.solve(x.T @ x + self.ridge * len(x) * np.eye(x.shape[1]), x.T @ y)
        self.center = float(
            np.mean(sum(self.terms(train).values()))
        )  # the fit leaves the level free: zero mean on train
        return self

    def terms(self, df: pd.DataFrame) -> dict[str, np.ndarray]:
        """The correction split by reception: ``{"answer": ..., "poll": ..., "final": ...}`` (metres)."""
        n_terms = len(self.beta) // len(self._keys())
        out = {r: np.zeros(len(df)) for r in self.receptions}
        for i, per in enumerate(self._blocks(df).values()):
            coef = self.beta[i * n_terms : (i + 1) * n_terms]
            for r, cols in per.items():
                out[r] += cols @ coef
        return out

    def term_m(self, df: pd.DataFrame) -> np.ndarray:
        return np.sum(list(self.terms(df).values()), axis=0) - self.center

    def to_dict(self) -> dict:
        """What a live implementation stores: feature scaling and the polynomial coefficients per function."""
        n_terms = len(self.beta) // len(self._keys())
        return {
            "degree": self.degree,
            "receptions": list(self.receptions),
            "features": ["x = log F2/F1", "y = log F3/F2", "gap = fp_gap_db"],
            "mean": self.mu.tolist(),
            "std": self.sd.tolist(),
            "clip": EDGE_CLIP,
            "unit": "m at weight 1",
            "coefficients": {
                f"b{b}" + (f"/{r}" if r else ""): self.beta[i * n_terms : (i + 1) * n_terms].tolist()
                for i, (b, r) in enumerate(self._keys())
            },
        }


def add_edge_corrected(
    samples: pd.DataFrame,
    degree: int = 3,
    receptions: Sequence[str] = RECEPTIONS,
    share: bool = True,
    group: str = "batch",
    suffix: str = "edge",
) -> pd.DataFrame:
    """Add ``term_<suffix>_m`` and ``err_<suffix>_m = err_m - term``, cross-fitted: the model that corrects a
    group (default a batch; any column works, e.g. the preamble) is fitted on all the *other* groups."""
    labels = samples[group].astype(str).to_numpy()
    if len(np.unique(labels)) < 2:
        raise ValueError("a held-out correction needs at least two groups to learn from the others")
    term = np.full(len(samples), np.nan)
    for g in np.unique(labels):
        test = labels == g
        term[test] = EdgeModel(degree, receptions, share).fit(samples[~test]).term_m(samples[test])
    samples[f"term_{suffix}_m"] = term
    samples[f"err_{suffix}_m"] = samples["err_m"] - term
    return samples


# ------------------------------------------------------------------------------------ evaluation


def pooled_sigma(df: pd.DataFrame, col: str, group: str = "batch") -> float:
    """Spread of ``col`` inside each group (group offsets removed), pooled by sample count, in metres."""
    x = df[col]
    ok = x.notna().to_numpy()
    g = x[ok].groupby(df[group].astype(str).to_numpy()[ok])
    return float(np.sqrt(np.average(g.var(), weights=g.size())))


def curve_p2p(phase01: np.ndarray, y: np.ndarray, k: int = 3) -> float:
    """Peak-to-peak (unit of ``y``) of a ``k``-harmonic periodic fit of ``y`` against a phase in cycles."""
    from .stats import harmonic_basis

    x = np.column_stack([np.ones(len(y)), harmonic_basis(phase01, k)])
    coef = np.linalg.lstsq(x, np.asarray(y, float), rcond=None)[0]
    grid = np.linspace(0, 1, 200, endpoint=False)
    return float(np.ptp(harmonic_basis(grid, k) @ coef[1:]))


def heldout_sigma(
    samples: pd.DataFrame,
    target: str,
    features: Sequence[str],
    group: str = "batch",
    model: str = "gbm",
    seed: int = 0,
) -> float:
    """Leave-one-group-out spread (m) of ``target`` after subtracting a fit of ``features``.

    ``model`` is ``"gbm"`` (gradient boosting, no assumption on the form) or ``"knn"`` (200 nearest neighbours
    on standardised features, i.e. a smoothed lookup table). Group offsets are removed, as everywhere else.
    Use it for "how much does this set of recorded fields know about the error", not as a deployable model.
    """
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.neighbors import KNeighborsRegressor

    labels = samples[group].astype(str).to_numpy()
    y = samples[target].to_numpy(float)
    x = samples[list(features)].to_numpy(float)
    if model == "knn":
        x = (x - x.mean(axis=0)) / x.std(axis=0)
    var, n = [], []
    for g in np.unique(labels):
        test = labels == g
        if model == "knn":
            fit = KNeighborsRegressor(200)
        else:
            fit = HistGradientBoostingRegressor(max_iter=150, max_leaf_nodes=15, random_state=seed)
        r = y[test] - fit.fit(x[~test], y[~test]).predict(x[test])
        var.append(np.var(r - r.mean()))
        n.append(test.sum())
    return float(np.sqrt(np.average(var, weights=n)))
