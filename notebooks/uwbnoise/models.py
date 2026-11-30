"""Noise models, a leave-one-batch-out scoreboard and generative samplers.

Every model describes the *error* ``err_m = raw_m - true_distance`` of one sample as
``loc(x) + scale(x) * noise`` with ``noise`` Gaussian or Student-t, where ``x`` are per-sample
covariates: condition columns, radio diagnostics, and periodic terms of the first-path phase
(``fp_phase``, the sub-tap position of the detected first path, which drives a deterministic error).
Models are fitted on training batches and scored on a held-out *batch*, because the claim we care
about is generalisation to a new session, not in-sample fit. To add a model, subclass ``NoiseModel``
(or just configure ``ParametricModel``) and add a factory to the dict passed to ``scoreboard``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from .stats import harmonic_basis


class NoiseModel:
    """Base class: subclasses implement ``_fit_loc_scale`` and ``predict``; the noise law is shared."""

    name = "model"

    def __init__(
        self, heavy_tail: bool = True, name: str | None = None, batch_col: str | None = None
    ) -> None:
        self.heavy_tail = heavy_tail
        self.batch_col = batch_col
        self.nu = np.inf
        self.t_scale = 1.0
        self.tau = 0.0  # sd of the unexplained per-batch offset (m); 0 unless ``batch_col`` is set
        if name:
            self.name = name

    # --- to implement
    def _fit_loc_scale(self, train: pd.DataFrame) -> None:
        raise NotImplementedError

    def _predict(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """Return ``(loc, scale)`` arrays in metres from the fitted covariate model (no batch effect)."""
        raise NotImplementedError

    # --- shared
    def predict(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """``(loc, scale)`` for every row, with the batch-offset variance ``tau^2`` added to ``scale^2``.

        ``tau`` is what a *new* batch of an already-known condition still differs by (re-mounting, drift).
        It is estimated in-sample, so very flexible models underestimate it.
        """
        loc, scale = self._predict(df)
        return loc, np.sqrt(scale**2 + self.tau**2)

    def fit(self, train: pd.DataFrame, max_tail_samples: int = 50000, seed: int = 0) -> NoiseModel:
        self._fit_loc_scale(train)
        within = train
        if self.batch_col:
            # ``tau`` = sd of per-batch offsets; scale and tail are refitted on within-batch errors.
            loc, _ = self._predict(train)
            offsets = (
                pd.Series(train["err_m"].to_numpy() - loc).groupby(train[self.batch_col].to_numpy()).mean()
            )
            self.tau = float(offsets.std(ddof=1)) if len(offsets) > 2 else 0.0
            within = train.assign(
                err_m=train["err_m"].to_numpy() - train[self.batch_col].map(offsets).to_numpy()
            )
            self._fit_loc_scale(within)
        if self.heavy_tail:
            loc, scale = self._predict(within)
            z = (within["err_m"].to_numpy() - loc) / scale
            if len(z) > max_tail_samples:
                z = np.random.default_rng(seed).choice(z, max_tail_samples, replace=False)
            nu, _, self.t_scale = stats.t.fit(z, floc=0)
            self.nu = float(min(nu, 200.0))
        return self

    @property
    def law(self):
        return stats.t(self.nu, scale=self.t_scale) if self.heavy_tail else stats.norm()

    def logpdf(self, df: pd.DataFrame) -> np.ndarray:
        loc, scale = self.predict(df)
        z = (df["err_m"].to_numpy() - loc) / scale
        return self.law.logpdf(z) - np.log(scale)

    def interval(self, df: pd.DataFrame, level: float = 0.9) -> tuple[np.ndarray, np.ndarray]:
        loc, scale = self.predict(df)
        q = (1 - level) / 2
        law = self.law
        return loc + scale * law.ppf(q), loc + scale * law.ppf(1 - q)


class LookupModel(NoiseModel):
    """Mean/std per exact combination of ``by`` columns; unseen combinations fall back to the global fit.

    With ``by=[]`` this is the global baseline (a single Gaussian/Student-t for everything).
    """

    def __init__(
        self,
        by: Sequence[str] = (),
        heavy_tail: bool = True,
        name: str | None = None,
        batch_col: str | None = None,
    ) -> None:
        super().__init__(
            heavy_tail, name or ("global" if not by else "lookup[" + ",".join(by) + "]"), batch_col
        )
        self.by = list(by)

    def _fit_loc_scale(self, train: pd.DataFrame) -> None:
        self.g_loc, self.g_scale = float(train["err_m"].mean()), float(train["err_m"].std())
        self.table: dict = {}
        if self.by:
            agg = train.groupby(self.by, observed=True)["err_m"].agg(["mean", "std"])
            self.table = {k: (r["mean"], r["std"]) for k, r in agg.iterrows()}

    def _key(self, df: pd.DataFrame) -> list:
        cols = [df[c].to_numpy() for c in self.by]
        return list(zip(*cols, strict=True)) if len(cols) > 1 else list(cols[0])

    def _predict(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        if not self.by:
            return np.full(len(df), self.g_loc), np.full(len(df), self.g_scale)
        keys = self._key(df)
        cache = {}
        for k in set(keys):
            mean, std = self.table.get(k, (None, None))
            cache[k] = (mean, std) if std and std > 0 else (self.g_loc, self.g_scale)
        out = np.array([cache[k] for k in keys])
        return out[:, 0], out[:, 1]


class ParametricModel(NoiseModel):
    """Bias and log-variance both linear in covariates; generalises to unseen condition combinations.

    ``categorical`` columns are one-hot encoded, ``numeric`` columns (e.g. ``distance_m``) are used
    as-is, ``diag`` columns (radio diagnostics, e.g. ``fp_gap_db``) are standardised and enter the
    *bias* (``diag_in_scale=True`` also lets them move the noise scale); standardised values are clipped
    to ``±diag_clip``. ``harmonics={"fp_phase": 3}``
    adds ``cos/sin(2 pi k phase)`` terms, k = 1..3, to the bias (and to the log-scale when
    ``harmonics_in_scale``), separately for every level of ``harmonics_by`` (a column or a list of
    columns, e.g. ``initiator``: each board's receiver has its own curve; a level never seen in training
    gets no phase term). ``loc = X b`` by ridge least squares, ``scale^2 = exp(X g) * c``
    where ``g`` regresses log squared residuals and ``c`` is a smearing factor restoring calibration.
    """

    def __init__(
        self,
        categorical: Sequence[str] = (),
        numeric: Sequence[str] = ("distance_m",),
        diag: Sequence[str] = (),
        diag_in_scale: bool = False,
        harmonics: dict[str, int] | None = None,
        harmonics_by: str | Sequence[str] | None = None,
        harmonics_in_scale: bool = True,
        diag_clip: float = 4.0,
        heavy_tail: bool = True,
        ridge: float = 1e-6,
        name: str | None = None,
        batch_col: str | None = None,
    ) -> None:
        super().__init__(heavy_tail, name or "parametric", batch_col)
        self.categorical, self.numeric, self.diag = list(categorical), list(numeric), list(diag)
        self.diag_in_scale, self.ridge = diag_in_scale, ridge
        self.harmonics, self.harmonics_by = dict(harmonics or {}), harmonics_by
        self.harmonics_in_scale = harmonics_in_scale
        self.diag_clip = diag_clip

    def _harmonic_block(self, df: pd.DataFrame) -> np.ndarray:
        blocks = [harmonic_basis(df[c].to_numpy(float), k) for c, k in self.harmonics.items()]
        if not blocks:
            return np.empty((len(df), 0))
        h = np.column_stack(blocks)
        if not self.harmonics_by:
            return h
        values = self._by_values(df)
        return np.column_stack([h * (values == lvl)[:, None] for lvl in self.by_levels])

    def _by_values(self, df: pd.DataFrame) -> np.ndarray:
        cols = [self.harmonics_by] if isinstance(self.harmonics_by, str) else list(self.harmonics_by)
        out = df[cols[0]].astype(str)
        for c in cols[1:]:
            out = out + "|" + df[c].astype(str)
        return out.to_numpy()

    def _design(self, df: pd.DataFrame, with_diag: bool, with_harmonics: bool = True) -> np.ndarray:
        cols = [np.ones(len(df))]
        cols += [df[c].to_numpy(float) for c in self.numeric]
        for c in self.categorical:
            values = df[c].astype(str).to_numpy()
            cols += [(values == lvl).astype(float) for lvl in self.levels[c]]
        if with_diag:
            # clipped so that a rare extreme diagnostic cannot blow up the exponential scale model
            lim = self.diag_clip
            cols += [
                np.clip((df[c].to_numpy(float) - self.d_mean[c]) / self.d_std[c], -lim, lim)
                for c in self.diag
            ]
        x = np.column_stack(cols)
        return np.column_stack([x, self._harmonic_block(df)]) if with_harmonics else x

    def _solve(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        a = x.T @ x + self.ridge * len(x) * np.eye(x.shape[1])
        return np.linalg.solve(a, x.T @ y)

    def _fit_loc_scale(self, train: pd.DataFrame) -> None:
        self.levels = {c: sorted(train[c].astype(str).unique()) for c in self.categorical}
        self.by_levels = sorted(set(self._by_values(train))) if self.harmonics_by else []
        self.d_mean = {c: float(train[c].mean()) for c in self.diag}
        self.d_std = {c: float(train[c].std()) or 1.0 for c in self.diag}
        y = train["err_m"].to_numpy(float)
        xb = self._design(train, with_diag=True)
        self.beta = self._solve(xb, y)
        resid = y - xb @ self.beta
        xs = self._design(train, with_diag=self.diag_in_scale, with_harmonics=self.harmonics_in_scale)
        self.gamma = self._solve(xs, np.log(np.maximum(resid**2, 1e-12)))
        self.smear = float(np.mean(resid**2 / np.exp(xs @ self.gamma)))

    def _predict(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        loc = self._design(df, with_diag=True) @ self.beta
        xs = self._design(df, with_diag=self.diag_in_scale, with_harmonics=self.harmonics_in_scale)
        return loc, np.sqrt(np.exp(xs @ self.gamma) * self.smear)

    def harmonic_part(self, df: pd.DataFrame) -> np.ndarray:
        """The periodic (first-path phase) part of the predicted bias, in metres.

        ``err_m - harmonic_part`` is a phase-corrected error: it removes only the deterministic
        sub-tap term and keeps every condition offset, so it can be analysed like the raw error.
        """
        h = self._harmonic_block(df)
        return h @ self.beta[-h.shape[1] :] if h.shape[1] else np.zeros(len(df))

    def to_dict(self) -> dict:
        """Everything needed to re-apply the model elsewhere (e.g. a host-side correction)."""
        return {
            "name": self.name,
            "categorical": self.categorical,
            "levels": self.levels,
            "numeric": self.numeric,
            "diag": self.diag,
            "diag_mean": self.d_mean,
            "diag_std": self.d_std,
            "diag_in_scale": self.diag_in_scale,
            "diag_clip": self.diag_clip,
            "harmonics": self.harmonics,
            "harmonics_by": self.harmonics_by,
            "harmonics_by_levels": self.by_levels,
            "harmonics_in_scale": self.harmonics_in_scale,
            "beta": self.beta.tolist(),
            "gamma": self.gamma.tolist(),
            "smear": self.smear,
            "noise": {
                "law": "student_t" if self.heavy_tail else "normal",
                "nu": self.nu,
                "scale": self.t_scale,
            },
            "tau_m": self.tau,
        }


def save_model(model: ParametricModel, path: Path, provenance: dict) -> Path:
    """Write ``model.to_dict()`` plus provenance (batches, settings, date) as JSON; never overwrites."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} exists: models are versioned, pick a new name")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"provenance": provenance, "model": model.to_dict()}, indent=1, default=str))
    return path


# ----------------------------------------------------------------------------------- evaluation


def leave_one_batch_out(
    make_model: Callable[[], NoiseModel],
    samples: pd.DataFrame,
    require: Sequence[str] = (),
    min_samples: int = 200,
    group: str = "batch",
    held_out: Sequence[str] | None = None,
) -> pd.DataFrame:
    """Fit on all other batches, score on the held-out one. One row per held-out batch.

    ``mean_ll`` is the mean log-density of the true errors (nats/sample, higher is better),
    ``cover90`` the share inside the model's 90% interval (target 0.90), ``bias_err_m`` the absolute
    error of the predicted mean offset. Rows missing any ``require`` column (diagnostics) are
    dropped for *every* model so that models are compared on identical data. ``held_out`` restricts
    which batches are scored (training always uses all the others), e.g. only batches that have a
    replicate, to measure "predict a repeat of a known condition".
    """
    data = samples.dropna(subset=list(require)) if require else samples
    labels = data[group].astype(str)
    rows = []
    for held in labels.unique():
        if held_out is not None and held not in held_out:
            continue
        mask = labels == held
        test = data[mask]
        if len(test) < min_samples:
            continue
        model = make_model().fit(data[~mask])
        lo, hi = model.interval(test)
        err = test["err_m"].to_numpy()
        loc, _ = model.predict(test)
        rows.append(
            {
                "group": held,
                "n": len(test),
                "mean_ll": float(np.mean(model.logpdf(test))),
                "cover90": float(np.mean((err >= lo) & (err <= hi))),
                "bias_err_m": float(abs(err.mean() - loc.mean())),
                "resid_std_m": float(np.std(err - loc)),
            }
        )
    return pd.DataFrame(rows)


def scoreboard(
    factories: dict[str, Callable[[], NoiseModel]],
    samples: pd.DataFrame,
    require: Sequence[str] = (),
    held_out: Sequence[str] | None = None,
    group: str = "batch",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return ``(summary, per_batch)`` for every model factory, best first by mean held-out log-lik.

    ``resid_std_m`` is the spread left after subtracting the predicted bias: the accuracy a user of
    the corrected range would see (``bias_err_m`` is the part of it that is a constant offset).
    """
    frames = []
    for name, factory in factories.items():
        df = leave_one_batch_out(factory, samples, require, group=group, held_out=held_out)
        df.insert(0, "model", name)
        frames.append(df)
    per_batch = pd.concat(frames, ignore_index=True)
    summary = (
        per_batch.groupby("model")
        .agg(
            mean_ll=("mean_ll", "mean"),
            median_ll=("mean_ll", "median"),
            worst_ll=("mean_ll", "min"),
            cover90=("cover90", "mean"),
            bias_err_m=("bias_err_m", "mean"),
            resid_std_m=("resid_std_m", "mean"),
            n_batches=("n", "size"),
        )
        .sort_values("mean_ll", ascending=False)
    )
    return summary, per_batch


# --------------------------------------------------------------------------------- generative


def estimate_phi(runs: Sequence[np.ndarray]) -> float:
    """Median lag-1 autocorrelation over runs, used as the AR(1) coefficient of the sampler."""
    vals = []
    for x in runs:
        x = np.asarray(x, float) - np.mean(x)
        if len(x) > 8 and np.var(x) > 0:
            vals.append(float(np.sum(x[1:] * x[:-1]) / np.sum(x * x)))
    return float(np.median(vals))


def simulate_runs(
    model: NoiseModel,
    condition: dict,
    n_runs: int,
    n_samples: int,
    phi: float = 0.0,
    seed: int = 0,
    batch_effect: bool = False,
) -> list[np.ndarray]:
    """Sample synthetic error series for a condition (the columns the model uses, e.g. ``distance_m``).

    Marginal law = the model's (Gaussian or Student-t); temporal dependence = AR(1) Gaussian copula with
    coefficient ``phi``, so the marginal is exact while the lag-1 correlation is approximate.
    ``batch_effect=True`` draws one N(0, tau) offset shared by all simulated runs (they form one batch).
    Only for models without per-sample diagnostics (those would need simulated diagnostics too).
    """
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame([condition] * n_samples)
    frame["err_m"] = 0.0
    loc, scale = model._predict(frame)
    if batch_effect:
        loc = loc + rng.normal(0, model.tau)
    law = model.law
    out = []
    for _ in range(n_runs):
        e = rng.standard_normal(n_samples)
        g = np.empty(n_samples)
        g[0] = e[0]
        for i in range(1, n_samples):
            g[i] = phi * g[i - 1] + np.sqrt(1 - phi**2) * e[i]
        out.append(loc + scale * law.ppf(stats.norm.cdf(g)))
    return out


def ar1_copula(n: int, phi: float, rng: np.random.Generator) -> np.ndarray:
    """Standard-normal AR(1) series (unit variance), the dependence carrier of the samplers."""
    e = rng.standard_normal(n)
    g = np.empty(n)
    g[0] = e[0]
    c = np.sqrt(1 - phi**2)
    for i in range(1, n):
        g[i] = phi * g[i - 1] + c * e[i]
    return g


def simulate_from_frames(
    model: NoiseModel,
    frames: Sequence[pd.DataFrame],
    phi: float = 0.0,
    seed: int = 0,
    batch_effect: bool = False,
) -> list[np.ndarray]:
    """Simulate one error series per covariate frame (e.g. the real ``fp_phase`` trajectory of a run).

    This is the *conditional* sampler: the deterministic part follows the given covariates, the
    remainder is the model's noise law with AR(1) copula dependence ``phi`` on the residual.
    """
    rng = np.random.default_rng(seed)
    offset = rng.normal(0, model.tau) if batch_effect and model.tau > 0 else 0.0
    law = model.law
    out = []
    for f in frames:
        f = f.assign(err_m=0.0)
        loc, scale = model._predict(f)
        g = ar1_copula(len(f), phi, rng)
        out.append(loc + offset + scale * law.ppf(stats.norm.cdf(g)))
    return out


def phase_increments(samples: pd.DataFrame, col: str = "fp_phase") -> np.ndarray:
    """Wrapped per-exchange phase steps in [0, 1) inside each unit: the empirical phase dynamics."""
    d = samples.groupby("unit", observed=True, sort=False)[col].diff().dropna().to_numpy()
    return np.mod(d, 1.0)


def simulate_phase_walk(increments: np.ndarray, n: int, seed: int = 0, block: int = 1) -> np.ndarray:
    """Phase trajectory driven by bootstrapped empirical increments (moving blocks of ``block`` steps).

    With fixed-period ranging the increments cluster around one value and the walk is a slow
    rotation (a deterministic tone after the phase-to-error curve); with jitter they spread out and
    the phase is close to i.i.d. uniform. ``block > 1`` keeps short-range structure of the steps.
    """
    rng = np.random.default_rng(seed)
    steps = []
    while len(steps) < n:
        i = rng.integers(0, max(1, len(increments) - block))
        steps.extend(increments[i : i + block])
    return np.mod(rng.random() + np.cumsum(steps[:n]), 1.0)


def out_of_fold(
    samples: pd.DataFrame,
    factory: Callable[[], NoiseModel],
    what: str = "harmonic_part",
    group: str = "batch",
) -> np.ndarray:
    """Per-row prediction from a model fitted *without* the row's own group (cross-fitting).

    ``what`` is ``"harmonic_part"`` (the phase term only, for a phase-corrected error), ``"loc"`` or
    ``"scale"``. With a single group the model is fitted in-sample (and says so via a warning column
    the caller should report).
    """
    labels = samples[group].astype(str).to_numpy()
    out = np.full(len(samples), np.nan)
    groups = np.unique(labels)
    for g in groups:
        test = labels == g
        train = ~test if len(groups) > 1 else test
        m = factory().fit(samples[train])
        part = samples[test]
        if what == "harmonic_part":
            out[test] = m.harmonic_part(part)
        else:
            loc, scale = m.predict(part)
            out[test] = loc if what == "loc" else scale
    return out


def add_phase_corrected(
    samples: pd.DataFrame, k: int = 3, by: Sequence[str] | None = ("initiator",), group: str = "batch"
) -> pd.DataFrame:
    """Add ``phase_term_m`` (cross-fitted first-path phase term) and ``err_pc_m = err_m - phase_term_m``.

    The curve of a batch is always learnt on the *other* batches (see notebook 03 for choosing ``k``/``by``).
    """
    by = list(by) if by else None

    def factory() -> ParametricModel:
        return ParametricModel(numeric=[], harmonics={"fp_phase": k}, harmonics_by=by, heavy_tail=False)

    samples["phase_term_m"] = out_of_fold(samples, factory, "harmonic_part", group)
    samples["err_pc_m"] = samples["err_m"] - samples["phase_term_m"]
    return samples


# ------------------------------------------------------------------ all three receptions (v3 records)

# reception -> (column of its first-path phase, column of its range weight, column of the receiving board)
RECEPTIONS = {
    "answer": ("fp_phase", "w_ans_rx", "board"),  # initiator receives the ANSWER
    "poll": ("pl_fp_phase", "w_poll_rx", "peer"),  # responder receives the POLL
    "final": ("fn_fp_phase", "w_final_rx", "peer"),  # responder receives the FINAL
}


class ReceiverPhaseModel:
    """``err = offset[initiator] + sum_k w_k * g_{board_k}(phase_k)`` over the logged receptions.

    Each *receiving board* has one periodic first-path-phase curve ``g`` (``k`` harmonics) shared by all
    its receptions; every reception contributes with its DS-TWR range weight ``w`` (0.50 ANSWER at the
    initiator, 0.35 POLL and 0.15 FINAL at the responder, see ``physics.rx_timestamp_weights``). With
    ``receptions=("answer",)`` this is the single-reception correction of notebook 03 section 3; adding
    ``"poll"`` and ``"final"`` (v3 records) tests whether the responder's receptions explain the rest.
    ``share=False`` fits a separate curve per (board, reception) instead: if the shared model scores as
    well on held-out batches, the curve is a property of the receiver, not of the frame type.
    Fitted by ridge least squares; rows need finite phases for the chosen receptions.
    """

    def __init__(
        self,
        k: int = 3,
        receptions: Sequence[str] = ("answer", "poll", "final"),
        share: bool = True,
        ridge: float = 1e-8,
    ):
        self.k, self.receptions, self.share, self.ridge = k, tuple(receptions), share, ridge

    def _keys(self) -> list[tuple[int, str | None]]:
        rs = [None] if self.share else list(self.receptions)
        return [(b, r) for b in self.boards for r in rs]

    def _blocks(self, df: pd.DataFrame) -> dict[tuple[int, str | None], dict[str, np.ndarray]]:
        """Per curve key, the design columns contributed by each reception (zeros when not applicable)."""
        out = {}
        for board, only in self._keys():
            per = {}
            for r in self.receptions:
                phase, weight, rx = RECEPTIONS[r]
                on = (df[rx].to_numpy() == board) * df[weight].to_numpy(float)
                if only is not None and r != only:
                    on = on * 0.0
                per[r] = harmonic_basis(df[phase].to_numpy(float), self.k) * on[:, None]
            out[(board, only)] = per
        return out

    def _block(self, df: pd.DataFrame) -> np.ndarray:
        return np.column_stack([sum(per.values()) for per in self._blocks(df).values()])

    def _design(self, df: pd.DataFrame) -> np.ndarray:
        init = df["board"].to_numpy()
        offsets = [(init == b).astype(float) for b in self.boards]
        return np.column_stack([*offsets, self._block(df)])

    def fit(self, train: pd.DataFrame) -> ReceiverPhaseModel:
        self.boards = sorted(set(train["board"]) | set(train["peer"]))
        x, y = self._design(train), train["err_m"].to_numpy(float)
        a = x.T @ x + self.ridge * len(x) * np.eye(x.shape[1])
        self.beta = np.linalg.solve(a, x.T @ y)
        self.n_offsets = len(self.boards)
        return self

    def phase_term(self, df: pd.DataFrame) -> np.ndarray:
        """The predicted periodic part of the error (metres), without the per-initiator offset."""
        return self._block(df) @ self.beta[self.n_offsets :]

    def terms(self, df: pd.DataFrame) -> dict[str, np.ndarray]:
        """The phase term split by reception: ``{"answer": ..., "poll": ..., "final": ...}`` (metres)."""
        width, out = 2 * self.k, {r: np.zeros(len(df)) for r in self.receptions}
        for i, per in enumerate(self._blocks(df).values()):
            coef = self.beta[self.n_offsets + i * width : self.n_offsets + (i + 1) * width]
            for r, cols in per.items():
                out[r] += cols @ coef
        return out

    def curve(self, board: int, grid: np.ndarray, reception: str | None = None) -> np.ndarray:
        """The receiver curve ``g`` of one board (metres per unit range weight) on a phase grid."""
        i = self._keys().index((board, None if self.share else reception))
        start = self.n_offsets + i * 2 * self.k
        return harmonic_basis(grid, self.k) @ self.beta[start : start + 2 * self.k]


def add_phase_corrected_full(
    samples: pd.DataFrame,
    k: int = 3,
    receptions: Sequence[str] = ("answer", "poll", "final"),
    group: str = "batch",
    suffix: str = "full",
    share: bool = True,
) -> pd.DataFrame:
    """Add ``phase_term_<suffix>_m`` and ``err_pc_<suffix>_m`` from a cross-fitted ``ReceiverPhaseModel``.

    Rows lacking a phase of any chosen reception (records before v3) get NaN. The curve of a batch is
    always learnt on the *other* batches (a single batch is fitted in-sample).
    """
    cols = [RECEPTIONS[r][0] for r in receptions]
    ok = samples[cols].notna().all(axis=1).to_numpy()
    term = np.full(len(samples), np.nan)
    labels = samples[group].astype(str).to_numpy()
    groups = np.unique(labels[ok])
    for g in groups:
        test = ok & (labels == g)
        train = ok & (labels != g) if len(groups) > 1 else test
        model = ReceiverPhaseModel(k, receptions, share).fit(samples[train])
        term[test] = model.phase_term(samples[test])
    samples[f"phase_term_{suffix}_m"] = term
    samples[f"err_pc_{suffix}_m"] = samples["err_m"] - term
    return samples
