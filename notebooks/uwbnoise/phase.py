"""The first-path phase of a DW3000 reception, and the timestamp error that depends on it.

The CIA reports the leading edge of every received frame as ``ipatov_fp_index`` = integer CIR tap
+ 1/64 tap (1 tap = 64 DTU = 1.0016 ns). The sub-tap part is the *phase* ``P`` (0..63 DTU here). Two
facts from the v2 telemetry carry everything this module does:

1. **The RX timestamp contains the phase.** ``(ra - fp_index) mod 64`` takes one value per board (plus
   a few 8-DTU steps that follow the clock-offset estimate), so the sub-tap part of a reception
   timestamp *is* the first-path phase. The intervals ``da = t3 - t2`` and ``rb = t6 - t3`` are
   differences against a scheduled TX time that is a constant modulo 64, so ``(-da) mod 64`` and
   ``rb mod 64`` are the phases of the responder's POLL and FINAL receptions up to a constant shift:
   all three phases of an exchange can be read from v2 records.
2. **The phase is not uniform, and that is the bias.** If the leading-edge estimator snaps positions
   towards some sub-tap values, the true sub-tap position (uniform over a run: the two crystals beat
   against each other) is mapped onto a non-uniform histogram of ``P``. Equalising that histogram
   (``F(P)`` = its CDF) gives back a uniform position, and the difference ``P - F(P)`` *is* the
   timestamp bias of the estimator at ``P``. It needs no ground truth, and it is invariant to the
   unknown constant shift above, so the same recipe works for all three receptions.

A bias ``b`` (taps) on a reception with DS-TWR weight ``w`` moves the range by ``c * tap * w * b``
(``physics.rx_timestamp_weights``). Raw data is never modified: terms and corrected errors are new columns.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np
import pandas as pd

from . import physics

TAP_DTU = physics.FP_INDEX_SCALE  # DTU per CIR tap: the phase has 64 bins
KAPPA_M = physics.C_AIR_M_S * physics.CIR_TAP_S  # metres of range per tap of timestamp error at weight 1
RECEPTIONS = ("answer", "poll", "final")
# reception -> (column of the receiving board, column of its range weight)
_RX = {"answer": ("board", "w_ans_rx"), "poll": ("peer", "w_poll_rx"), "final": ("peer", "w_final_rx")}


# ------------------------------------------------------------------------------------ the three phases


def phase_bins(s: pd.DataFrame, prefer_logged: bool = True) -> pd.DataFrame:
    """Integer phase (0..63, 1 DTU = 1/64 tap) of the ANSWER, POLL and FINAL receptions of every exchange.

    ANSWER (initiator) is ``ipatov_fp_index mod 64``. The responder's receptions are read from the logged
    intervals: ``(-da) mod 64`` (POLL) and ``rb mod 64`` (FINAL), phases up to a constant shift and up to
    the clock-offset step of the timestamp (see module docstring). When every row carries the v3
    responder diagnostics (``pl_/fn_fp_index``) and ``prefer_logged`` is set, those exact phases are used.
    """
    if s[["ipatov_fp_index", "da_dtu", "rb_dtu"]].isna().any().any():
        raise ValueError("rows without fp_index or intervals: drop them before decoding the phases")
    ans = np.rint(s["ipatov_fp_index"].to_numpy(float)).astype(np.int64) % TAP_DTU
    out = {"ph_answer": ans}
    logged = prefer_logged and bool(s["pl_fp_index"].notna().all()) and bool(s["fn_fp_index"].notna().all())
    if logged:
        out["ph_poll"] = np.rint(s["pl_fp_index"].to_numpy(float)).astype(np.int64) % TAP_DTU
        out["ph_final"] = np.rint(s["fn_fp_index"].to_numpy(float)).astype(np.int64) % TAP_DTU
    else:
        out["ph_poll"] = (-np.rint(s["da_dtu"].to_numpy(float)).astype(np.int64)) % TAP_DTU
        out["ph_final"] = np.rint(s["rb_dtu"].to_numpy(float)).astype(np.int64) % TAP_DTU
    return pd.DataFrame(out, index=s.index)


def clock_step_dtu(s: pd.DataFrame) -> pd.Series:
    """Offset of the ANSWER timestamp from ``fp_index`` in DTU, relative to the commonest value per initiator.

    ``(ra - fp_index) mod 512`` is constant up to steps of 8 DTU (1/8 tap): the receiver adds a
    clock-offset compensation to the timestamp (preamble length x crystal offset, quantised). The steps
    follow ``clock_ppm`` and ``cia_diag1``; the error follows the *fp phase*, not the shifted timestamp.
    """
    raw = (np.rint(s["ra_dtu"].to_numpy(float)) - np.rint(s["ipatov_fp_index"].to_numpy(float))) % 512
    raw = pd.Series(raw, index=s.index)
    ref = raw.groupby(s["initiator"].to_numpy()).transform(lambda x: x.mode().iloc[0])
    return ((raw - ref + 256) % 512) - 256


def phase_sum(s: pd.DataFrame, a: str = "ra_dtu", b: str = "da_dtu") -> np.ndarray:
    """``(a - b) mod 64`` in cycles: the sum of two reception phases plus a constant.

    ``ra - da = 2 ToF + (clock offset) x da`` up to timestamp noise, so this is ``2 ToF + e da`` modulo
    one tap: the quantity that locks the POLL phase to the ANSWER phase (see notebook 03a section 4).
    """
    d = np.rint(s[a].to_numpy(float)) - np.rint(s[b].to_numpy(float))
    return (d % TAP_DTU) / TAP_DTU


def smooth_circular(s: pd.DataFrame, cycles: np.ndarray, window: int = 61) -> pd.Series:
    """Rolling circular mean (in cycles) of ``cycles`` inside every unit: the slow part of a phase."""
    angle = 2 * np.pi * np.asarray(cycles, float)
    unit = s["unit"].to_numpy()

    def roll(x: np.ndarray) -> np.ndarray:
        return (
            pd.Series(x)
            .groupby(unit)
            .transform(lambda v: v.rolling(window, center=True, min_periods=window // 3).mean())
            .to_numpy()
        )

    return pd.Series(
        np.angle(roll(np.cos(angle)) + 1j * roll(np.sin(angle))) / (2 * np.pi) % 1, index=s.index
    )


def circular_mean(cycles: np.ndarray) -> tuple[float, float]:
    """Mean direction (cycles in [0, 1)) and resultant length (1 = all equal, 0 = uniform)."""
    z = np.exp(2j * np.pi * np.asarray(cycles, float)).mean()
    return float(np.angle(z) / (2 * np.pi) % 1), float(abs(z))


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
    origin of ``P`` only adds a constant, so the table does not care about the unknown decode constant.
    """
    h = occupancy(bins, smooth) / TAP_DTU
    cdf = np.cumsum(h) - h / 2
    b = (np.arange(TAP_DTU) + 0.5) / TAP_DTU - cdf
    return b - float((h * b).sum())


class PixelLock:
    """One implied-bias table per (receiving board, reception), turned into a range term per exchange.

    ``fit`` only uses the phases (no ground truth). ``terms`` gives the metres each reception adds to the
    range, ``KAPPA_M * w * table[phase]``; the corrected error is ``err_m - term_m``. Rows whose board has
    no table (never seen when fitting) get NaN.
    """

    def __init__(self, receptions: Sequence[str] = RECEPTIONS, smooth: int = 1) -> None:
        self.receptions, self.smooth = tuple(receptions), smooth
        self.tables: dict[tuple[int, str], np.ndarray] = {}

    def fit(self, s: pd.DataFrame, bins: pd.DataFrame | None = None) -> PixelLock:
        bins = phase_bins(s) if bins is None else bins
        self.tables = {}
        for r in self.receptions:
            rx = s[_RX[r][0]].to_numpy()
            for b in np.unique(rx):
                self.tables[(int(b), r)] = implied_bias_taps(bins[f"ph_{r}"].to_numpy()[rx == b], self.smooth)
        return self

    def terms(self, s: pd.DataFrame, bins: pd.DataFrame | None = None) -> dict[str, np.ndarray]:
        bins = phase_bins(s) if bins is None else bins
        out = {}
        for r in self.receptions:
            rx, w = s[_RX[r][0]].to_numpy(), s[_RX[r][1]].to_numpy(float)
            ph = bins[f"ph_{r}"].to_numpy()
            term = np.full(len(s), np.nan)
            for (b, rr), table in self.tables.items():
                if rr == r:
                    m = rx == b
                    term[m] = KAPPA_M * w[m] * table[ph[m]]
            out[r] = term
        return out

    def term_m(self, s: pd.DataFrame, bins: pd.DataFrame | None = None) -> np.ndarray:
        return np.sum(list(self.terms(s, bins).values()), axis=0)

    def to_dict(self) -> dict:
        """What a live implementation stores: 64 bias values (taps) per receiving board and reception."""
        return {
            "version": 1,
            "unit": "tap",
            "kappa_m_per_tap": KAPPA_M,
            "tables": {f"b{b}/{r}": t.tolist() for (b, r), t in sorted(self.tables.items())},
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
    leave-one-batch-out test of a stored table (a group whose board is unseen gets NaN).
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


def online_term_m(
    unit: pd.DataFrame,
    window: int = 1000,
    refresh: int = 50,
    warmup: int = 200,
    receptions: Sequence[str] = RECEPTIONS,
    smooth: int = 1,
    bins: pd.DataFrame | None = None,
) -> np.ndarray:
    """Causal version for one unit in time order: the tables of sample ``i`` use only samples before ``i``.

    Tables are rebuilt every ``refresh`` samples from the last ``window`` samples (what a live node could do
    with a running histogram); the first ``warmup`` samples get NaN.
    """
    bins = phase_bins(unit) if bins is None else bins
    out = np.full(len(unit), np.nan)
    for i in range(warmup, len(unit), refresh):
        past = slice(max(0, i - window), i)
        model = PixelLock(receptions, smooth).fit(unit.iloc[past], bins.iloc[past])
        now = slice(i, min(len(unit), i + refresh))
        out[now] = model.term_m(unit.iloc[now], bins.iloc[now])
    return out


def online_term_by_unit(
    s: pd.DataFrame,
    window: int = 1000,
    refresh: int = 50,
    warmup: int = 300,
    receptions: Sequence[str] = RECEPTIONS,
    smooth: int = 1,
) -> pd.Series:
    """``online_term_m`` for every unit of ``s`` (rows of a unit in time order), aligned to ``s.index``."""
    out = pd.Series(np.nan, index=s.index)
    for _, g in s.groupby("unit", observed=True, sort=False):
        out.loc[g.index] = online_term_m(g, window, refresh, warmup, receptions, smooth)
    return out


def scale_check(err: np.ndarray, term: np.ndarray) -> dict[str, float]:
    """Regress the error on the predicted term: ``scale`` should be ~1 if the table describes the real bias.

    ``var_removed`` is what subtracting the term with scale 1 does (negative = it adds error).
    """
    m = np.isfinite(err) & np.isfinite(term)
    e, t = err[m] - err[m].mean(), term[m] - term[m].mean()
    scale = float(e @ t / (t @ t))
    return {"scale": scale, "var_removed": float(1 - np.var(e - t) / np.var(e)), "n": int(m.sum())}


# -------------------------------------------------------------------------------------- curves / toy


def binned_mean(
    x: np.ndarray, y: np.ndarray, bins: int = 32, lo: float = 0.0, hi: float = 1.0
) -> pd.DataFrame:
    """Mean, std and count of ``y`` in equal bins of ``x`` (no cluster s.e.: see ``stats.binned_stats``)."""
    edges = np.linspace(lo, hi, bins + 1)
    idx = np.clip(np.digitize(x, edges) - 1, 0, bins - 1)
    g = pd.Series(np.asarray(y, float)).groupby(idx)
    centres = (edges[:-1] + edges[1:]) / 2
    return pd.DataFrame(
        {"x": centres[g.mean().index], "mean": g.mean(), "std": g.std(), "n": g.size()}
    ).reset_index(drop=True)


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


# ------------------------------------------------------------------------- locks between receptions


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


def lock_scan(
    s: pd.DataFrame, model: PixelLock, dppm: float = 0.0, dd_m: float = 0.0, bins: pd.DataFrame | None = None
) -> np.ndarray:
    """Range term (m) if the crystal offset were ``dppm`` ppm higher and the distance ``dd_m`` larger.

    The ANSWER phase is what it is; the POLL and FINAL phases follow from the locks of ``lock_residual``:
    ``+e da`` and ``-e db`` for the clock, ``+2 dd / c`` for the distance. The tables stay fixed, so this
    predicts how the *apparent* single-phase curve changes with ppm and distance.
    """
    bins = phase_bins(s) if bins is None else bins
    da, db = s["da_dtu"].to_numpy(float), s["db_dtu"].to_numpy(float)
    dist = two_tof_dtu(dd_m)
    shift = {"poll": dist + dppm * 1e-6 * da, "final": dist - dppm * 1e-6 * db, "answer": 0.0 * da}
    moved = bins.copy()
    for r, sh in shift.items():
        moved[f"ph_{r}"] = (bins[f"ph_{r}"].to_numpy() + np.rint(sh).astype(np.int64)) % TAP_DTU
    return model.term_m(s, moved)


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


def amplitude_vs_ppm(s: pd.DataFrame, width: float = 0.1, min_n: int = 2500, k: int = 3) -> pd.DataFrame:
    """Peak-to-peak (mm) of the error-vs-ANSWER-phase curve in bins of the crystal offset.

    The bin variable is the per-unit rolling median of ``clock_ppm`` (201 exchanges): the per-exchange one is
    computed from the same timestamps as the range, so binning on it would select on the error itself.
    """
    ppm = (
        s["clock_ppm"]
        .groupby(s["unit"].to_numpy())
        .transform(lambda v: v.rolling(201, center=True, min_periods=50).median())
        .to_numpy()
    )
    rows = []
    for lo in np.arange(np.floor(np.nanmin(ppm) / width) * width, np.nanmax(ppm), width):
        m = (ppm >= lo) & (ppm < lo + width)
        if m.sum() >= min_n:
            p2p = 1e3 * curve_p2p(s["fp_phase"].to_numpy()[m], s["err_m"].to_numpy()[m], k)
            rows.append({"ppm": lo + width / 2, "p2p_mm": p2p, "n": int(m.sum())})
    return pd.DataFrame(rows, columns=["ppm", "p2p_mm", "n"])
