"""DW3000 / DS-TWR constants and per-sample timing quantities derived from the v2 telemetry.

Every v2 range record carries the four DS-TWR intervals in DW3000 time units (DTU, ~15.65 ps):

``ra`` = initiator round  (poll TX -> answer RX, initiator clock)
``db`` = initiator reply  (answer RX -> final TX, initiator clock)
``da`` = responder reply  (poll RX -> answer TX, responder clock)
``rb`` = responder round  (answer TX -> final RX, responder clock)

From them the range can be recomputed without the 0.1 mm print rounding, the crystal offset
between the boards measured, and the sensitivity of the range to each RX timestamp derived.
"""

from __future__ import annotations

import numpy as np
from uwb_lab.core import DGC_STEP_DB, FIRST_PATH_SCALE, RX_LEVEL_OFFSET_DB, RX_POWER_SHIFT

C_AIR_M_S = 299_702_547.0  # same constant as the firmware (qorvo_port.c)
DTU_S = 1.0 / (499.2e6 * 128)  # one DW3000 time unit
CIR_TAP_S = 1.0 / (2 * 499.2e6)  # one accumulator (CIR) sample, ~1.0016 ns
CIR_TAP_M = CIR_TAP_S * C_AIR_M_S  # ~0.300 m of *path*; a timestamp error t costs c*t*w of range
FP_INDEX_SCALE = 64  # ipatov_fp_index is fixed point 10.6: integer tap + 6 fractional bits

# Nominal relative TX power of the dashboard presets (docs/EXPERIMENTS.md), not calibrated dBm.
TX_POWER_DB = {
    "0xfefefefe": 0.0,
    "0x9e9e9e9e": -3.0,
    "0x85858585": -6.0,
    "0x4a4a4a4a": -9.0,
    "0x3d3d3d3d": -12.0,
    "0x48484848": -15.0,
    "0x30303030": -18.0,
}


def tof_dtu(ra, rb, da, db):
    """Asymmetric DS-TWR time of flight, exactly as the firmware computes it (DTU)."""
    ra, rb, da, db = (np.asarray(v, float) for v in (ra, rb, da, db))
    return (ra * rb - da * db) / (ra + rb + da + db)


def range_m(ra, rb, da, db):
    """Full-precision range in metres (the telemetry ``raw_m`` is the same value rounded to 0.1 mm)."""
    return tof_dtu(ra, rb, da, db) * DTU_S * C_AIR_M_S


def clock_offset_ppm(ra, rb, da, db):
    """Initiator crystal frequency relative to the responder, in ppm.

    ``ra + db`` (poll TX -> final TX) and ``da + rb`` (poll RX -> final RX) span the same physical
    interval, measured by the two clocks.
    """
    ra, rb, da, db = (np.asarray(v, float) for v in (ra, rb, da, db))
    return ((ra + db) / (da + rb) - 1.0) * 1e6


def rx_timestamp_weights(ra, rb, da, db) -> dict[str, np.ndarray]:
    """Sensitivity of the ToF to an error on each RX timestamp (dimensionless, they sum to 1).

    ``w_answer_rx`` is the initiator's answer RX (the frame whose diagnostics are logged);
    ``w_poll_rx`` and ``w_final_rx`` are the responder's two receptions, whose first-path data is not
    logged. A timestamp error ``dt`` on reception k moves the range by ``C * w_k * dt``.
    """
    ra, rb, da, db = (np.asarray(v, float) for v in (ra, rb, da, db))
    s = ra + rb + da + db
    t = (ra * rb - da * db) / s
    return {"w_answer_rx": (rb + da) / s, "w_poll_rx": db / s + t / s, "w_final_rx": ra / s - t / s}


def fp_phase(fp_index):
    """Sub-tap position of the detected first path in [0, 1): the fractional part of ``ipatov_fp_index``."""
    return (np.asarray(fp_index, float) % FP_INDEX_SCALE) / FP_INDEX_SCALE


def fp_tap(fp_index):
    """Integer CIR tap of the detected first path."""
    return np.asarray(fp_index, float) // FP_INDEX_SCALE


def cir_features(re, im, fp_index, first_tap) -> dict[str, np.ndarray]:
    """Shape features of raw CIR windows (N x n arrays, Ipatov accumulator around the first path).

    ``fp_rel`` = first-path position inside the window in taps; the amplitudes are |CIR|. A direct (LOS)
    path is the strongest and arrives first: ``peak_minus_fp`` ~ 0 and ``fp_to_peak`` ~ 1. Obstruction
    or multipath puts a stronger later tap behind a weak first path (``peak_minus_fp`` > 0,
    ``fp_to_peak`` < 1) and more energy late in the window (``late_energy``).
    """
    re, im = np.atleast_2d(np.asarray(re, float)), np.atleast_2d(np.asarray(im, float))
    mag = np.hypot(re, im)
    n = mag.shape[1]
    fp_rel = np.asarray(fp_index, float) / FP_INDEX_SCALE - np.asarray(first_tap, float)
    i0 = np.clip(np.floor(fp_rel).astype(int), 0, n - 1)
    rows = np.arange(len(mag))
    peak = mag.argmax(axis=1)
    energy = mag**2
    after = np.arange(n)[None, :] > (peak + 3)[:, None]
    total = energy.sum(axis=1)
    before = np.arange(n)[None, :] < np.maximum(i0 - 2, 1)[:, None]  # taps well ahead of the first path
    return {
        "fp_rel": fp_rel,
        "peak_tap": peak.astype(float),
        "peak_amp": mag[rows, peak],
        "fp_amp": mag[rows, i0],
        "peak_minus_fp": peak - fp_rel,
        "fp_to_peak": mag[rows, i0] / np.maximum(mag[rows, peak], 1e-12),
        "late_energy": np.where(total > 0, (energy * after).sum(axis=1) / np.maximum(total, 1e-12), np.nan),
        "noise_floor": (mag * before).sum(axis=1) / before.sum(axis=1),
    }


def receive_levels(count, power, f1, f2, f3, dgc=None) -> dict[str, np.ndarray]:
    """Received levels of one reception from its raw CIA diagnostics (vectorised ``uwb_lab.core``).

    ``power`` and ``F1..F3`` are measured after the receiver's digital gain control, 6 dB per step
    (``dgc``, record v4). Returns, per sample:

    - ``rx_level_db`` / ``fp_level_db``: whole-channel and first-path level *before* the gain step, in dB.
      Always available (record v2+), but only comparable between receptions at the same gain step, for
      example inside one condition.
    - ``rx_power_dbm`` / ``fp_power_dbm``: received levels in dBm, ``level + 6 * dgc``; NaN without ``dgc``.
    - ``fp_gap_db``: RX minus first-path level. The gain step cancels, so it is valid for every record.
    """
    count, power, f1, f2, f3 = (np.asarray(v, dtype=float) for v in (count, power, f1, f2, f3))
    with np.errstate(divide="ignore", invalid="ignore"):
        rx = 10 * np.log10(power * 2**RX_POWER_SHIFT / count**2) - RX_LEVEL_OFFSET_DB
        fp = 10 * np.log10((f1**2 + f2**2 + f3**2) / FIRST_PATH_SCALE**2 / count**2) - RX_LEVEL_OFFSET_DB
    rx, fp = np.where(np.isfinite(rx), rx, np.nan), np.where(np.isfinite(fp), fp, np.nan)
    gain = np.full(rx.shape, np.nan) if dgc is None else DGC_STEP_DB * np.asarray(dgc, dtype=float)
    return {
        "rx_level_db": rx,
        "fp_level_db": fp,
        "rx_power_dbm": rx + gain,
        "fp_power_dbm": fp + gain,
        "fp_gap_db": rx - fp,
    }
