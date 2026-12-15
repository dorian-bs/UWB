"""Records v3/v4: responder diagnostics, gain steps, temperatures, boot id, CIR windows."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from uwb_lab.core import LabState, SessionRecorder, derive_diagnostics, parse_cir_line, parse_range_line

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "epuck-stm32-main/ThirdParty/qorvo_dw3/platform"

V4 = {
    "type": "range", "v": 4, "board": 1, "peer": 2, "seq": 7, "time_ms": 1000, "raw_m": 1.0123,
    "corrected_m": 1.0123, "valid": True, "radio_revision": 3, "ipatov_power": 700, "ipatov_f1": 38000,
    "ipatov_f2": 44000, "ipatov_f3": 25000, "ipatov_fp_index": 47117, "ipatov_accum_count": 459,
    "ipatov_dgc": 3, "cia_diag1": 5, "ra_dtu": 1, "rb_dtu": 2, "da_dtu": 3, "db_dtu": 4,
    "pl_fp_index": 47301, "pl_accum": 459, "pl_power": 712, "pl_f1": 40001, "pl_f2": 44002, "pl_f3": 26003,
    "pl_dgc": 2,
    "fn_fp_index": 47822, "fn_accum": 460, "fn_power": 4000000001, "fn_f1": 70000, "fn_f2": 1, "fn_f3": 0,
    "fn_dgc": 7,
    "temp_init_cdeg": 3412, "temp_resp_cdeg": -250, "boot": "0badf00d",
}  # fmt: skip
GAIN_STEPS = ("ipatov_dgc", "pl_dgc", "fn_dgc")
# What v3 firmware wrote: the same record without the gain steps.
V3 = {**{k: v for k, v in V4.items() if k not in GAIN_STEPS}, "v": 3}


def parse(**changes):
    record = {**V4, **changes}
    return parse_range_line(json.dumps({k: v for k, v in record.items() if v is not None}))


def test_v4_record_keeps_every_field_and_derives_levels_with_the_gain_step_of_each_reception():
    sample = parse()
    assert sample is not None and sample["v"] == 4
    for key in ("pl_fp_index", "fn_power", "temp_init_cdeg", "temp_resp_cdeg", "boot", *GAIN_STEPS):
        assert sample[key] == V4[key]
    derived = derive_diagnostics(sample)
    assert derived["temp_init_c"] == pytest.approx(34.12) and derived["temp_resp_c"] == pytest.approx(-2.5)
    for prefix in ("", "pl_", "fn_"):
        assert derived[f"{prefix}rx_power_dbm"] is not None and derived[f"{prefix}fp_gap_db"] is not None
    # The responder's POLL reception is a different frame from the logged ANSWER: its values differ.
    assert derived["pl_rx_power_dbm"] != derived["rx_power_dbm"]
    # Each reception is corrected with its own gain step; the gap needs none.
    shifted = derive_diagnostics(parse(ipatov_dgc=4, pl_dgc=5))
    assert shifted["rx_power_dbm"] == pytest.approx(derived["rx_power_dbm"] + 6)
    assert shifted["pl_fp_power_dbm"] == pytest.approx(derived["pl_fp_power_dbm"] + 18)
    assert shifted["fn_rx_power_dbm"] == pytest.approx(derived["fn_rx_power_dbm"])
    assert shifted["fp_gap_db"] == pytest.approx(derived["fp_gap_db"])


def test_v3_records_still_parse_but_have_no_absolute_level():
    sample = parse_range_line(json.dumps(V3))
    assert sample is not None and sample["v"] == 3 and "ipatov_dgc" not in sample and "pl_dgc" not in sample
    derived = derive_diagnostics(sample)
    for prefix in ("", "pl_", "fn_"):
        assert derived[f"{prefix}rx_power_dbm"] is None and derived[f"{prefix}fp_power_dbm"] is None
        assert derived[f"{prefix}fp_gap_db"] is not None
    # The same record with its gain steps gives the same gap.
    assert derive_diagnostics(parse())["fp_gap_db"] == pytest.approx(derived["fp_gap_db"])


def test_v4_without_responder_data_or_temperatures_still_parses():
    keys = [k for k in V4 if k.startswith(("pl_", "fn_")) or k.startswith("temp_")]
    sample = parse(**dict.fromkeys(keys))
    assert sample is not None and "pl_fp_index" not in sample and "temp_init_cdeg" not in sample
    assert "pl_rx_power_dbm" not in derive_diagnostics(sample)
    old = {k: v for k, v in V4.items() if k not in (*keys, *GAIN_STEPS, "boot")}
    assert parse_range_line(json.dumps({**old, "v": 2}))["v"] == 2  # records of earlier firmware


@pytest.mark.parametrize(
    "changes",
    [
        {"pl_f2": None},  # a group is complete or absent
        {"pl_dgc": None},  # ... including its gain step
        {"fn_dgc": 8},
        {"ipatov_dgc": None},  # v4 always carries the ANSWER gain step
        {"ipatov_dgc": -1},
        {"fn_fp_index": 70000},
        {"pl_power": -1},
        {"temp_init_cdeg": 40000},
        {"boot": "xyz"},
        {"boot": 12345678},
    ],
)
def test_v4_rejects_inconsistent_fields(changes):
    assert parse(**changes) is None


CIR = {
    "type": "cir", "v": 1, "board": 1, "seq": 9, "time_ms": 4242, "boot": "0badf00d", "fp_index": 47117,
    "first_tap": 728, "n": 3, "re": [1, -2, 3], "im": [4, 5, -6],
}  # fmt: skip


def test_cir_lines_are_parsed_never_counted_as_malformed_and_recorded(tmp_path):
    window = parse_cir_line(json.dumps(CIR))
    assert window is not None and window["re"] == [1, -2, 3] and window["first_tap"] == 728
    for bad in ({"n": 4}, {"re": [1, 2, 9999999999]}, {"v": 2}, {"boot": "zz"}):
        assert parse_cir_line(json.dumps({**CIR, **bad})) is None

    state = LabState()
    assert state.add_line(json.dumps(CIR)) is None
    assert state.pending_cir is not None and state.cir_windows == 1
    assert state.malformed_lines == 0 and state.ignored_lines == 0

    recorder = SessionRecorder(tmp_path)
    session = recorder.start("cir", "test")
    recorder.record_cir(state.pending_cir)
    recorder.stop()
    lines = (session / "cir.ndjson").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["seq"] == 9
    assert json.loads((session / "manifest.json").read_text())["cir_count"] == 1
    plain = SessionRecorder(tmp_path)
    other = plain.start("plain", "test")
    plain.stop()
    assert not (other / "cir.ndjson").exists()  # created only when a window arrives


def test_runtime_records_cir_windows_next_to_the_telemetry(client):
    from uwb_lab import app as app_module

    runtime = app_module.runtime
    session = runtime.recorder.start("cir run", "test")
    asyncio.run(runtime.ingest(json.dumps(CIR)))
    asyncio.run(runtime.ingest(json.dumps(V4)))
    runtime.recorder.stop()
    assert len((session / "cir.ndjson").read_text().splitlines()) == 1
    assert len((session / "telemetry.ndjson").read_text().splitlines()) == 1  # telemetry stays range-only


def test_cir_route_needs_the_boards(client):
    assert client.post("/api/radio/cir", json={"every": 100}).status_code == 409
    assert client.post("/api/radio/cir", json={"every": -1}).status_code == 422


@pytest.mark.skipif(shutil.which("cc") is None, reason="native C compiler unavailable")
def test_lines_written_by_the_firmware_formatter_parse_on_the_host():
    """The real firmware formatter (compiled natively) and the host parser agree on the wire format."""
    exe = ROOT / f".telemetry-emit-{os.getpid()}"
    try:
        subprocess.run(
            [
                "cc", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{PLATFORM}",
                str(ROOT / "host/tests/firmware/telemetry_test.c"), str(PLATFORM / "qorvo_telemetry.c"),
                "-o", str(exe),
            ],
            check=True, capture_output=True, text=True,
        )  # fmt: skip
        lines = subprocess.run(
            [str(exe), "emit"], check=True, capture_output=True, text=True
        ).stdout.splitlines()
    finally:
        exe.unlink(missing_ok=True)
    full, no_peer, cir = lines
    sample = parse_range_line(full)
    assert sample is not None and sample["v"] == 4 and sample["boot"] == "0badf00d"
    assert sample["pl_fp_index"] == 47301 and sample["fn_power"] == 4000000001
    assert (sample["ipatov_dgc"], sample["pl_dgc"], sample["fn_dgc"]) == (3, 2, 7)
    assert sample["temp_init_cdeg"] == 3412 and sample["temp_resp_cdeg"] == -250
    assert sample["ra_dtu"] == 83190451 and sample["raw_m"] == pytest.approx(0.9791)
    bare = parse_range_line(no_peer)
    assert bare is not None and "pl_fp_index" not in bare and "temp_init_cdeg" not in bare
    window = parse_cir_line(cir)
    assert window is not None and window["re"] == [1, -1, 4, 5] and window["im"] == [2, 3, -2, 6]
    assert len(full) < 1024  # fits one firmware log line (QORVO_LOG_LINE_MAX)


def test_a_changed_boot_id_counts_as_a_reboot_per_board():
    state = LabState()
    line = lambda **c: json.dumps({**V4, **c})  # noqa: E731
    state.add_line(line(board=1, seq=1))
    state.add_line(line(board=2, seq=1, boot="11111111"))  # the other board after a role swap: not a reboot
    state.add_line(line(board=1, seq=2))
    assert state.boot_changes == 0
    state.add_line(line(board=1, seq=3, boot="22222222"))
    assert state.boot_changes == 1
