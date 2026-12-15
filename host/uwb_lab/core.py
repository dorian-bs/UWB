from __future__ import annotations

import json
import math
import os
import re
import statistics
import time
import uuid
from collections import deque
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def write_json_atomic(path: Path, value: object) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class Prior:
    revision: int
    mode: str
    expected_distance_m: float
    uncertainty_m: float
    node_a_m: tuple[float, float, float] | None
    node_b_m: tuple[float, float, float] | None
    note: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _finite_float(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be a number") from error
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _bounded_int(value: Any, name: str, lower: int, upper: int) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")
    if not lower <= value <= upper:
        raise ValueError(f"{name} must be between {lower} and {upper}")
    return value


def _point(value: Any, name: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{name} must contain x, y and z")
    return tuple(_finite_float(item, name) for item in value)  # type: ignore[return-value]


def make_prior(payload: dict[str, Any], revision: int) -> Prior:
    mode = str(payload.get("mode", "distance"))
    uncertainty = _finite_float(payload.get("uncertainty_m", 0.0), "uncertainty_m")
    if uncertainty < 0:
        raise ValueError("uncertainty_m cannot be negative")

    node_a = None
    node_b = None
    if mode == "distance":
        expected = _finite_float(payload.get("distance_m"), "distance_m")
    elif mode == "positions":
        node_a = _point(payload.get("node_a_m"), "node_a_m")
        node_b = _point(payload.get("node_b_m"), "node_b_m")
        expected = math.dist(node_a, node_b)
    else:
        raise ValueError("mode must be 'distance' or 'positions'")

    if expected < 0 or expected > 1000:
        raise ValueError("expected distance must be between 0 and 1000 metres")

    return Prior(
        revision=revision,
        mode=mode,
        expected_distance_m=expected,
        uncertainty_m=uncertainty,
        node_a_m=node_a,
        node_b_m=node_b,
        note=str(payload.get("note", ""))[:200],
        created_at=utc_now(),
    )


RECORD_VERSIONS = (1, 2, 3, 4)
DGC_MAX = 7  # DGC_DECISION, the receiver's gain step, is a 3-bit index

V2_DIAGNOSTIC_FIELDS: dict[str, tuple[int, int]] = {
    "ipatov_power": (0, 0xFFFFFFFF),
    "ipatov_f1": (0, 0xFFFFFFFF),
    "ipatov_f2": (0, 0xFFFFFFFF),
    "ipatov_f3": (0, 0xFFFFFFFF),
    "ipatov_fp_index": (0, 0xFFFF),
    "ipatov_accum_count": (0, 0xFFFF),
    "cia_diag1": (0, 0xFFFFFFFF),
}
# v4: the receiver's gain step for the ANSWER frame. The power fields above are measured after it, so a
# received level needs it (see derive_diagnostics).
V4_DIAGNOSTIC_FIELDS: dict[str, tuple[int, int]] = {"ipatov_dgc": (0, DGC_MAX)}

# v3: CIA diagnostics of the two frames the responder received (POLL "pl_", FINAL "fn_"), carried back
# in the REPORT frame. A group is present completely or not at all (old responder firmware); from v4 on
# it includes the gain step "dgc".
PEER_FIELDS: dict[str, tuple[int, int]] = {
    "fp_index": (0, 0xFFFF),
    "accum": (0, 0xFFFF),
    "power": (0, 0xFFFFFFFF),
    "f1": (0, 0xFFFFFFFF),
    "f2": (0, 0xFFFFFFFF),
    "f3": (0, 0xFFFFFFFF),
}
PEER_FIELDS_V4: dict[str, tuple[int, int]] = {**PEER_FIELDS, "dgc": (0, DGC_MAX)}
PEER_PREFIXES = ("pl_", "fn_")
# Die temperatures in centi-degrees C (initiator, responder); optional, int16.
TEMPERATURE_FIELDS = ("temp_init_cdeg", "temp_resp_cdeg")

# Optional DS-TWR round-trip/reply intervals in DW3000 time units (Ra, Rb, Da, Db); recorded
# unchanged so the range and the clock offset can be recomputed offline.
INTERVAL_FIELDS = ("ra_dtu", "rb_dtu", "da_dtu", "db_dtu")

# The keys of a firmware range record, in the order the firmware writes them (replay keeps exactly these).
RANGE_WIRE_FIELDS = (
    "type", "v", "board", "peer", "seq", "time_ms", "raw_m", "corrected_m", "valid", "radio_revision",
    *V2_DIAGNOSTIC_FIELDS, *V4_DIAGNOSTIC_FIELDS, *INTERVAL_FIELDS,
    *(f"{prefix}{name}" for prefix in PEER_PREFIXES for name in PEER_FIELDS_V4),
    *TEMPERATURE_FIELDS, "boot",
)  # fmt: skip

# Received level, DW3000 User Manual 4.7.2/4.7.3 and the Qorvo driver (deca_rsl.c):
#   level = 10 log10(power * 2^21 / N^2) + 6 * D - A            (whole channel, "RX power")
#   level = 10 log10((F1^2 + F2^2 + F3^2) / N^2) + 6 * D - A    (first path, F in units of 1/4)
# N = accumulated preamble symbols, D = DGC_DECISION (the receiver's gain step, 6 dB each: power and F are
# measured after it), A = 121.7 for a 64 MHz PRF. 2^21 is for the DW3000 C0 silicon; D0/E0 parts use 2^17.
RX_LEVEL_OFFSET_DB = 121.7
RX_POWER_SHIFT = 21
DGC_STEP_DB = 6.0
FIRST_PATH_SCALE = 4.0


def _power_metrics(
    count: int | None,
    power: int,
    f1: int,
    f2: int,
    f3: int,
    dgc: int | None,
    prefix: str = "",
) -> dict[str, float | None]:
    """Levels of one reception. Without its gain step (records before v4) only the gap is known:
    both levels carry the same unknown 6 * D, which cancels in the difference."""
    names = (f"{prefix}rx_power_dbm", f"{prefix}fp_power_dbm", f"{prefix}fp_gap_db")
    if not count:
        return dict.fromkeys(names)
    rx_level = fp_level = None
    if power > 0:
        rx_level = 10 * math.log10(power * 2**RX_POWER_SHIFT / count**2) - RX_LEVEL_OFFSET_DB
    fp_energy = (f1**2 + f2**2 + f3**2) / FIRST_PATH_SCALE**2
    if fp_energy > 0:
        fp_level = 10 * math.log10(fp_energy / count**2) - RX_LEVEL_OFFSET_DB
    gap = rx_level - fp_level if rx_level is not None and fp_level is not None else None
    gain = None if dgc is None else DGC_STEP_DB * dgc
    return {
        names[0]: None if rx_level is None or gain is None else rx_level + gain,
        names[1]: None if fp_level is None or gain is None else fp_level + gain,
        names[2]: gap,
    }


def derive_diagnostics(sample: dict[str, Any]) -> dict[str, float | None]:
    """Derive power metrics (dB) from raw v2+ diagnostics. Raw fields are left untouched.

    ``rx_power_dbm`` and ``fp_power_dbm`` are received levels and need the gain step (record v4); they are
    None for older records. fp_gap_db = RX power - first-path power needs no gain step and is always
    derived: a large gap means the first path is weak compared to the total energy, which is the usual
    multipath / NLOS indicator. For v3+ records the same metrics are derived for the responder's receptions
    (``pl_`` POLL, ``fn_`` FINAL) and the temperatures are converted to degrees C (``temp_init_c``,
    ``temp_resp_c``).
    """
    derived = _power_metrics(
        sample.get("ipatov_accum_count"),
        sample["ipatov_power"],
        sample["ipatov_f1"],
        sample["ipatov_f2"],
        sample["ipatov_f3"],
        sample.get("ipatov_dgc"),
    )
    for prefix in PEER_PREFIXES:
        if f"{prefix}accum" in sample:
            derived.update(
                _power_metrics(
                    sample[f"{prefix}accum"],
                    sample[f"{prefix}power"],
                    sample[f"{prefix}f1"],
                    sample[f"{prefix}f2"],
                    sample[f"{prefix}f3"],
                    sample.get(f"{prefix}dgc"),
                    prefix,
                )
            )
    for field in TEMPERATURE_FIELDS:
        if field in sample:
            derived[field.replace("_cdeg", "_c")] = sample[field] / 100.0
    return derived


def parse_range_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{") or len(line) > 2048:
        return None
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(message, dict) or message.get("type") != "range":
        return None
    version = message.get("v")
    if version not in RECORD_VERSIONS:
        return None

    try:
        sample = {
            "type": "range",
            "v": int(version),
            "board": int(message["board"]),
            "peer": int(message["peer"]),
            "seq": int(message["seq"]),
            "time_ms": int(message["time_ms"]),
            "raw_m": _finite_float(message["raw_m"], "raw_m"),
            "corrected_m": _finite_float(message["corrected_m"], "corrected_m"),
            "valid": message["valid"] is True,
            "host_time": utc_now(),
        }
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if sample["seq"] < 0 or sample["time_ms"] < 0:
        return None
    if not 0 <= sample["raw_m"] <= 1000 or not 0 <= sample["corrected_m"] <= 1000:
        return None
    if sample["v"] >= 2:
        try:
            for field, (lower, upper) in V2_DIAGNOSTIC_FIELDS.items():
                sample[field] = _bounded_int(message[field], field, lower, upper)
            if sample["v"] >= 4:
                for field, (lower, upper) in V4_DIAGNOSTIC_FIELDS.items():
                    sample[field] = _bounded_int(message[field], field, lower, upper)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
    if sample["v"] >= 3:
        try:
            peer_fields = PEER_FIELDS_V4 if sample["v"] >= 4 else PEER_FIELDS
            for prefix in PEER_PREFIXES:
                if any(f"{prefix}{name}" in message for name in peer_fields):
                    for name, (lower, upper) in peer_fields.items():
                        field = f"{prefix}{name}"
                        sample[field] = _bounded_int(message[field], field, lower, upper)
            for field in TEMPERATURE_FIELDS:
                if field in message:
                    sample[field] = _bounded_int(message[field], field, -32767, 32767)
            if "boot" in message:
                boot = message["boot"]
                if type(boot) is not str or not re.fullmatch(r"[0-9a-f]{8}", boot):
                    return None
                sample["boot"] = boot
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
    if "radio_revision" in message:
        revision = message["radio_revision"]
        if type(revision) is not int or not 0 <= revision <= 0xFFFFFFFF:
            return None
        sample["radio_revision"] = revision
    try:
        for field in INTERVAL_FIELDS:
            if field in message:
                sample[field] = _bounded_int(message[field], field, 0, 0xFFFFFFFF)
    except (TypeError, ValueError, OverflowError):
        return None
    return sample


CIR_MAX_SAMPLES = 128
CIR_SAMPLE_LIMIT = 1 << 23  # 24-bit signed accumulator samples


def parse_cir_line(line: str) -> dict[str, Any] | None:
    """Occasional raw CIR window (Ipatov accumulator around the first path) from the initiator."""
    line = line.strip()
    if not line.startswith("{") or len(line) > 4096:
        return None
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(message, dict) or message.get("type") != "cir" or message.get("v") != 1:
        return None
    try:
        count = _bounded_int(message["n"], "n", 1, CIR_MAX_SAMPLES)
        window: dict[str, Any] = {
            "type": "cir",
            "v": 1,
            "board": _bounded_int(message["board"], "board", 0, 255),
            "seq": _bounded_int(message["seq"], "seq", 0, 0xFFFFFFFF),
            "time_ms": _bounded_int(message["time_ms"], "time_ms", 0, 0xFFFFFFFF),
            "fp_index": _bounded_int(message["fp_index"], "fp_index", 0, 0xFFFF),
            "first_tap": _bounded_int(message["first_tap"], "first_tap", 0, 0xFFFF),
            "host_time": utc_now(),
        }
        for part in ("re", "im"):
            values = message[part]
            if not isinstance(values, list) or len(values) != count:
                return None
            window[part] = [_bounded_int(v, part, -CIR_SAMPLE_LIMIT, CIR_SAMPLE_LIMIT - 1) for v in values]
        boot = message.get("boot")
        if boot is not None:
            if type(boot) is not str or not re.fullmatch(r"[0-9a-f]{8}", boot):
                return None
            window["boot"] = boot
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return window


def parse_diag_line(line: str) -> dict[str, Any] | None:
    """Firmware loss-diagnostic counters; informational, never a sample."""
    line = line.strip()
    if not line.startswith("{") or len(line) > 2048:
        return None
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(message, dict) or message.get("type") != "diag":
        return None
    return message


def is_json_like_line(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("{") and len(stripped) <= 2048


class LabState:
    def __init__(self, history_size: int = 300, rolling_size: int = 20) -> None:
        self.samples: deque[dict[str, Any]] = deque(maxlen=history_size)
        self.residuals: deque[float] = deque(maxlen=rolling_size)
        self.priors: list[Prior] = []
        self.total_samples = 0
        self.ignored_lines = 0
        self.malformed_lines = 0
        self.sequence_gaps = 0
        self.boot_changes = 0  # a board's boot id changed: it rebooted, radio revisions restarted
        self.boots: dict[int, str] = {}
        self.last_sequence: int | None = None
        self.last_board: int | None = None
        self.last_diag: dict[str, Any] | None = None
        self.pending_cir: dict[str, Any] | None = None  # taken by the runtime, which records it
        self.cir_windows = 0
        self.recent_ignored: deque[str] = deque(maxlen=5)
        self.last_sample_monotonic: float | None = None

    @property
    def prior(self) -> Prior | None:
        return self.priors[-1] if self.priors else None

    def set_prior(self, payload: dict[str, Any]) -> Prior:
        prior = make_prior(payload, len(self.priors) + 1)
        self.priors.append(prior)
        self.residuals.clear()
        return prior

    def add_line(self, line: str) -> dict[str, Any] | None:
        sample = parse_range_line(line)
        if sample is None:
            if not line.strip():
                return None
            diag = parse_diag_line(line)
            if diag is not None:
                self.last_diag = diag
                return None
            cir = parse_cir_line(line)
            if cir is not None:
                self.pending_cir = cir
                self.cir_windows += 1
                return None
            if is_json_like_line(line):
                self.malformed_lines += 1
            else:
                self.ignored_lines += 1
                self.recent_ignored.append(line.strip()[:200])
            return None

        if sample["v"] >= 2:
            sample.update(derive_diagnostics(sample))
        sequence = sample["seq"]
        # A different initiator numbers its own exchanges, so a swap is not a gap.
        if (
            self.last_board == sample["board"]
            and self.last_sequence is not None
            and (sequence > self.last_sequence + 1)
        ):
            self.sequence_gaps += sequence - self.last_sequence - 1
        boot = sample.get("boot")
        if boot is not None:
            if self.boots.get(sample["board"], boot) != boot:
                self.boot_changes += 1
            self.boots[sample["board"]] = boot
        self.last_sequence = sequence
        self.last_board = sample["board"]
        self.total_samples += 1
        self.last_sample_monotonic = time.monotonic()

        prior = self.prior
        if prior is not None:
            residual = sample["corrected_m"] - prior.expected_distance_m
            self.residuals.append(residual)
            sample.update(
                {
                    "prior_revision": prior.revision,
                    "expected_m": prior.expected_distance_m,
                    "residual_m": residual,
                    "rolling_bias_m": statistics.fmean(self.residuals),
                    "rolling_std_m": statistics.pstdev(self.residuals),
                }
            )
        else:
            sample.update(
                {
                    "prior_revision": None,
                    "expected_m": None,
                    "residual_m": None,
                    "rolling_bias_m": None,
                    "rolling_std_m": None,
                }
            )
        self.samples.append(sample)
        return sample


class SessionRecorder:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.session_dir: Path | None = None
        self.telemetry_file: Any = None
        self.priors_file: Any = None
        self.radio_file: Any = None
        self.cir_file: Any = None  # opened on the first CIR window: most sessions have none
        self.started_at: str | None = None
        self.sample_count = 0
        self.cir_count = 0

    @property
    def active(self) -> bool:
        return self.session_dir is not None

    def start(self, name: str, source: str, *, parent: Path | None = None) -> Path:
        if self.active:
            raise ValueError("a recording is already active")
        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip()).strip("-") or "session"
        stamp = datetime.now(UTC).strftime("%y%m%d-%H%M")
        base = (parent if parent is not None else self.root) / f"{stamp}-{safe_name}"
        session_dir, attempt = base, 1
        while session_dir.exists():
            attempt += 1
            session_dir = base.with_name(f"{base.name}-{attempt}")
        session_dir.mkdir(parents=True, exist_ok=False)
        self.started_at = utc_now()
        manifest = {
            "format_version": 1,
            "name": name.strip() or "session",
            "source": source,
            "started_at": self.started_at,
            "completed": False,
        }
        write_json_atomic(session_dir / "manifest.json", manifest)
        with ExitStack() as stack:
            telemetry = stack.enter_context((session_dir / "telemetry.ndjson").open("a", encoding="utf-8"))
            priors = stack.enter_context((session_dir / "priors.ndjson").open("a", encoding="utf-8"))
            radio = stack.enter_context((session_dir / "radio.ndjson").open("a", encoding="utf-8"))
            self.telemetry_file, self.priors_file, self.radio_file = telemetry, priors, radio
            stack.pop_all()
        self.sample_count = 0
        self.cir_count = 0
        self.session_dir = session_dir
        return session_dir

    def record_sample(self, sample: dict[str, Any]) -> None:
        if self.telemetry_file is not None:
            self.telemetry_file.write(json.dumps(sample, separators=(",", ":")) + "\n")
            self.telemetry_file.flush()
            self.sample_count += 1

    def record_cir(self, window: dict[str, Any]) -> None:
        if self.session_dir is None:
            return
        if self.cir_file is None:
            self.cir_file = (self.session_dir / "cir.ndjson").open("a", encoding="utf-8")
        self.cir_file.write(json.dumps(window, separators=(",", ":")) + "\n")
        self.cir_file.flush()
        self.cir_count += 1

    def record_prior(self, prior: Prior) -> None:
        if self.priors_file is not None:
            self.priors_file.write(json.dumps(prior.to_dict(), separators=(",", ":")) + "\n")
            self.priors_file.flush()

    def record_radio(self, event: dict[str, Any]) -> None:
        if self.radio_file is not None:
            self.radio_file.write(json.dumps(event, separators=(",", ":")) + "\n")
            self.radio_file.flush()

    def stop(self, *, completed: bool = True, reason: str | None = None) -> Path:
        if self.session_dir is None:
            raise ValueError("no recording is active")
        session_dir = self.session_dir
        errors: list[OSError] = []
        try:
            for stream in (self.telemetry_file, self.priors_file, self.radio_file, self.cir_file):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError as error:
                        errors.append(error)
            manifest_path = session_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.update(
                {
                    "completed": completed and not errors,
                    "ended_at": utc_now(),
                    "sample_count": self.sample_count,
                    **({"cir_count": self.cir_count} if self.cir_count else {}),
                    "reason": "; ".join(str(error) for error in errors) if errors else reason,
                }
            )
            write_json_atomic(manifest_path, manifest)
            if errors:
                raise OSError(f"Recording close failed: {manifest['reason']}") from errors[0]
        finally:
            self.session_dir = None
            self.telemetry_file = None
            self.priors_file = None
            self.radio_file = None
            self.cir_file = None
            self.sample_count = 0
            self.cir_count = 0
        return session_dir
