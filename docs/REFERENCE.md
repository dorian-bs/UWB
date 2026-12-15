# Reference: Contracts and Formats

Interfaces that cross component boundaries. Code layout: [CODEMAP.md](CODEMAP.md).

## Range telemetry (STM32 → host)

The initiator emits one UTF-8 JSON line per successful exchange, mixed with human-readable debug text.
The host ignores lines it cannot parse and counts malformed JSON-like lines. Emitted in
`epuck-stm32-main/ThirdParty/qorvo_dw3/platform/qorvo_port.c` (search `\"type\":\"range\"`), parsed by
`parse_range_line()` in `host/uwb_lab/core.py`.

```json
{"type":"range","v":4,"board":1,"peer":2,"seq":42,"time_ms":41000,"raw_m":2.1234,"corrected_m":2.1012,"valid":true,"radio_revision":5,"ipatov_power":123456,"ipatov_f1":1000,"ipatov_f2":2000,"ipatov_f3":3000,"ipatov_fp_index":512,"ipatov_accum_count":128,"ipatov_dgc":3,"cia_diag1":42,"ra_dtu":1000000,"rb_dtu":1100000,"da_dtu":900000,"db_dtu":950000,"pl_fp_index":47301,"pl_accum":459,"pl_power":712,"pl_f1":40001,"pl_f2":44002,"pl_f3":26003,"pl_dgc":2,"fn_fp_index":47822,"fn_accum":460,"fn_power":700,"fn_f1":39000,"fn_f2":43000,"fn_f3":25000,"fn_dgc":3,"temp_init_cdeg":3412,"temp_resp_cdeg":3560,"boot":"0badf00d"}
```

| Field | Meaning |
| --- | --- |
| `v` | Schema version. 1 (core fields only), 2 (adds the diagnostics) and 3 (adds the responder's data, temperatures and boot id) are still accepted; 4 adds the receiver gain step of every reception |
| `board`, `peer` | Initiator and responder IDs |
| `seq`, `time_ms` | Initiator sequence counter and device time (ms). Each initiator has its own clock/`seq` |
| `raw_m`, `corrected_m` | Metres. `raw_m` is never overwritten |
| `valid` | Exchange completed |
| `radio_revision` | uint32 identifying the active radio configuration; resets on boot |
| `ipatov_*`, `cia_diag1` | DW3000 CIA diagnostics, taken from the ANSWER frame (the only measured frame the initiator receives). `ipatov_f1..f3` have two fractional bits |
| `ipatov_dgc` (v4) | `DGC_DECISION` (0–7, `dwt_get_dgcdecision()`) of that reception: the receiver's gain step, 6 dB each. `ipatov_power` and `f1..f3` are measured *after* it, so a received level needs it (see below). Required from v4 on |
| `ra_dtu`, `rb_dtu`, `da_dtu`, `db_dtu` | DS-TWR round-trip (Ra, Rb) and reply (Da, Db) intervals in DTU (optional). `ToF = (Ra·Rb − Da·Db)/(Ra+Rb+Da+Db)` recomputes the range offline |
| `pl_*`, `fn_*` (v3) | The **responder's** CIA diagnostics of the two frames it received, POLL (`pl_`) and FINAL (`fn_`): `fp_index`, `accum` (= accumulated symbols), `power`, `f1`, `f2`, `f3`, and from v4 `dgc`, same meaning as the `ipatov_*` fields. Carried back in the REPORT frame. A group is complete or absent (responder on older firmware) |
| `temp_init_cdeg`, `temp_resp_cdeg` (v3) | DW3000 die temperature of the initiator / responder in centi-degrees C (int16, OTP-calibrated, a few °C absolute accuracy, much better relative). Read at most once per second while the radio is idle; absent when unavailable |
| `boot` (v3) | 8 hex digits, identifies the emitting board's boot. Mixed from the chip UID and timing noise at the first host command (or the first range record); changes on every reset, never 0 |

The host validates bounded, finite values and adds a UTC timestamp, then derives (raw fields untouched) the
metrics below and, from v3, `temp_init_c` / `temp_resp_c` (°C).

### Derived power metrics

With `N = ipatov_accum_count` (responder receptions: `pl_accum`, `fn_accum`) and `D` the gain step of that reception
(`ipatov_dgc`, `pl_dgc`, `fn_dgc`), after Qorvo's `deca_rsl.c` and the DW3000 manual, 4.7.2 / 4.7.3:

- `rx_power_dbm = 10·log10(ipatov_power·2^21 / N²) + 6·D − 121.7`
- `fp_power_dbm = 10·log10(((f1² + f2² + f3²) / 16) / N²) + 6·D − 121.7` (`f1..f3` carry two fractional bits, hence `/ 16`)
- `fp_gap_db = rx_power_dbm − fp_power_dbm`. Growing gap = weak direct path (rule of thumb: >6 dB suspicious, >10 dB likely NLOS). It is
  positive: the first path cannot hold more energy than the whole channel

The `6·D` term matters: with digital gain control (on for 64 MHz PRF) the receiver raises its gain by 6 dB per step
as the signal weakens and the registers are read after that gain, so without `D` the level barely changes when the
received signal does (a −12 dB TX power change moved it by a few tenths of a dB). `D` cancels in the gap, so the gap
is derived for every record version; **`rx_power_dbm` and `fp_power_dbm` need v4 and are `None` for older records**.
Constants not read from the radio: `121.7` is the manual's value for 64 MHz PRF; `2^21` is for the DW3000 C0 silicon
(D0/E0 parts such as the DW3110 use `2^17`, 12 dB less). Treat absolute levels as ±a few dB and compare them
relatively.

Recordings made before v4 store `rx_power_dbm`, `fp_power_dbm` and `fp_gap_db` computed without `D` and with the first path
12 dB too high (so the stored gap is negative). They are never used: the sweep analysis and the notebooks derive the
levels again from the raw fields. The notebooks add, per reception, `rx_level_db` / `fp_level_db` (the same levels
*before* the gain step, defined for every record, comparable only between receptions at the same gain step, for
example within one condition) next to the absolute `rx_power_dbm` / `fp_power_dbm` (NaN without `D`).

### REPORT frame extension (responder → initiator)

The REPORT frame carries the responder's three timestamps (payload bytes 15–29) followed by a 45-byte extension
(little endian): `[30]` extension version (2), `[31..32]` responder die temperature (int16 centi-degrees C, `0x8000` =
unavailable), `[33..53]` POLL reception, `[54..74]` FINAL reception, each `fp_index u16, accum_count u16, power u32,
f1 u32, f2 u32, f3 u32, dgc u8` (`dgc` ≤ 7, larger values reject the extension). The payload is 75 bytes (frame 77 with CRC). **Flash both boards with the same firmware**: an
extension of another version is skipped (the range still counts), so a mixed pair records no responder diagnostics. Packing and the range
record formatter are in `qorvo_telemetry.c` (compiled and tested natively; the host parser is tested against its output).

The responder reads the POLL diagnostics right after it has scheduled the ANSWER (so the delayed TX is unaffected) and
the FINAL diagnostics before building the REPORT; the temperature is read between the REPORT and the next reception
(initiator: before each POLL), the only moments the radio is idle.

Lines are up to ~750 bytes, so `QORVO_LOG_LINE_MAX` is 1024 and JSON lines use a static format buffer (the MCU
stack is 1 KB). At 115200 baud the UART/ESP32 path carries about 14 records/s (was about 25); USB is unaffected.

### CIR window line (optional, initiator)

With `CIR <N>` enabled the initiator also emits, every N-th exchange and right after that exchange's range record:

```json
{"type":"cir","v":1,"board":1,"seq":42,"time_ms":41000,"boot":"0badf00d","fp_index":47117,"first_tap":728,"n":32,"re":[...],"im":[...]}
```

`re`/`im` are the raw 24-bit signed Ipatov accumulator samples `first_tap … first_tap+n−1` (the first path of the
ANSWER frame sits at `fp_index/64 − first_tap`, 8 taps into the window unless clamped). The accumulator is read after
the FINAL has been scheduled; it is overwritten by the REPORT reception, so this is the only moment. Windows are
recorded to `cir.ndjson` next to the run's `telemetry.ndjson` (not into it: the analyses read that file as range
records) and never enter `LabState` samples. **Not yet validated on hardware**, off by default.

Host-added, plot-only fields: `expected_m`, `residual_m`, `rolling_bias_m`, `rolling_std_m`, `direction`,
sample rate and requested rate. Recordings keep the raw record plus the prior-derived values at record time.

**Changing this record:** edit both sides together, bump `v`, update this file and the fixtures.

### Diag line (USB CDC only)

After `DIAG` is enabled the board prints `{"type":"diag","v":1,...}` once per second: tick/wall time,
polls, ISR duty, reply latency, timeouts, `log_drop`/`log_drop_json`, `cdc_drop`/`cdc_drop_json`,
`uart_skip`/`uart_skip_json`, watchdog counters `wdg_irq`/`wdg_rx`/`wdg_tx`. The host keeps the latest in
`LabState.last_diag`; diag lines are never samples. `/api/status` also reports `stalled` (connected but no
range record for 5 s), `recent_ignored` (last five non-JSON lines) and `boot_changes` (a board's `boot` id changed:
it rebooted; also counted per run in the batch `health_delta`, and runs with a reboot fail the notebook quality gates).

## USB radio control (host ↔ STM32, protocol v1)

Newline-framed ASCII, decimal integers, uint32 request ID. Parsed in the STM32 main loop.

```text
UWB <id> GET
UWB <id> PAUSE
UWB <id> SET <revision> <period_ms> <channel> <preamble> <data_rate> <tx_power> [<tx_ant_dly> <rx_ant_dly> [<jitter_ms>]]
UWB <id> RESUME
UWB <id> ROLE <TX|RX>
UWB <id> DIAG <flags 0-15|OFF>
UWB <id> CIR <every 0-10000|OFF>
```

Replies are matched by request ID and include board state; rejections add `error`:

```json
{"type":"control","v":1,"id":42,"ok":true,"board":1,"role":"tx","revision":1,"period_ms":200,"channel":9,"preamble":128,"data_rate":6800,"tx_power":2694881440,"running":false,"tx_ant_dly":16369,"rx_ant_dly":16369,"jitter_ms":0,"boot":"0badf00d","fw":"438f7fe2-dirty@2611301524"}
```

`boot` is the boot id of the records (same value) and `fw` the firmware build: `git describe --always --dirty`
plus the configure time `yymmddHHMM` UTC (`CMakeLists.txt`), so two builds of one dirty tree differ. Both are absent on
older firmware and are stored in every radio snapshot (`radio.ndjson`, batch manifest), so a recording names the
exact firmware and boot of each board.

| Setting | Values |
| --- | --- |
| `SET` | Board must be paused. Firmware period 10–10000 ms; host guard 20–10000 ms (50 Hz) |
| channel / preamble / data rate | 5 or 9 / 64, 128, 256, 512, 1024 / 850 or 6800 kbps |
| `tx_power` | Raw uint32 `TX_POWER` register; host accepts only seven presets (see [EXPERIMENTS.md](EXPERIMENTS.md#tx-power-register)) |
| `tx_ant_dly`, `rx_ant_dly` | 0–65535 DTU. Short `SET` forms keep the current delays. GET/ACK reports them; absence = old firmware (calibration apply disabled) |
| `jitter_ms` | 0–50, `jitter_ms + 10 ≤ period_ms`. TX waits `period_ms ± U(jitter_ms)` before each poll. GET/ACK reports it; absence = old firmware |
| `ROLE` | Switches a paused board between initiator and responder at runtime |
| `CIR` | Raw CIR window every N-th exchange on whichever board initiates (0/`OFF` = off). Works while running; not part of the radio revision, not persisted (a reboot turns it off) |
| `DIAG` | Bit mask, works while running. 0 default; 1 legacy blocking log; 2 legacy SysTick TX scheduling; 4 drop all non-JSON text; 8 print per-exchange narration. Resets counters; not persisted |

Persistence: each successful `SET` is saved to flash sector 11 (magic `UWB2` + checksum; older `UWB1` records
load with jitter off) and re-applied at boot; an invalid record falls back to compile-time defaults.
The UI imports the boards' values on page load. There is no UART/TCP control path.

### Coordination (`radio.py`)

Dual-serial applies to both boards: read state → pause both → `SET` the same revision/config → verify by
`GET` → resume responder first, then initiator. Failure or cancellation triggers rollback with a new
revision. If compatibility cannot be confirmed, reachable boards stay paused and unknown states stay
visible. Best effort, not atomic. Role swap uses the same pause/verify/resume pattern; a swap is not
counted as a sequence gap, and the analysis treats each direction block as its own segment.
Slow WebSocket viewers have send deadlines and are dropped; discarded USB lines increment
`telemetry_dropped`. ACK dispatch is independent of the 300-line telemetry queue.

## HTTP and WebSocket API

FastAPI's `/docs` shows request schemas. Invalid inputs return 422; unavailable hardware or failed
coordination returns 409.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/status`, `/api/samples` | Runtime health/state; recent samples |
| `WS /ws` | Initial sample snapshot, then live samples |
| `POST /api/prior` | Apply a revisioned prior |
| `POST /api/recording/start`, `/stop` | Manual recording |
| `POST /api/radio` | Apply `sampling_hz`, `channel`, `preamble`, `data_rate`, `tx_power` (+ delays/jitter) to both boards |
| `POST /api/radio/cir` | `{"every": N}` sends `CIR N` to both boards (0 = off); needs the dual-serial source and no running batch, so switch it on before starting one |
| `POST /api/direction/swap` | Swap initiator/responder (demo flips a flag) |
| `POST /api/calibration/start`, `/stop`, `/apply` | Capture, stop, apply a completed capture by ID (no browser-supplied registers) |
| `POST /api/experiments/start`, `/next`, `/stop` | Batch scheduling; `next` releases a run waiting under `manual_start` |
| `POST /api/experiments/sweep` | Exploratory sweep: `{batch, channel[], preamble[], data_rate[], tx_power[], sampling_hz[], jitter_ms, shuffle}` runs one batch per combination (at most 200), applying the radio settings before each. `batch` supplies the timing and name prefix and must not use `manual_start`. A combination that fails is recorded and skipped; an operator stop, a disconnect or a radio error ends the sweep. Progress is `sweep` in `/api/status`; `/api/experiments/stop` stops it. Without the dual-serial source the radio step is skipped (demo) |
| `GET /api/experiments`, `/api/experiments/{batch_id}` | Saved batches / run summaries |
| `GET /api/sweeps`, `/api/sweeps/{sweep_id}/analysis?field=corrected_m\|raw_m` | Sweeps found in the archive (`sweep_id`, `name`, `started_at`, `planned`, `recorded`), and the comparison of one: `combinations` (one row of metrics and `settings` per batch, including ones with no usable data), `factors` (settings that vary, with levels), `fixed` (settings that do not), `effects` (per metric, per varying factor: `share` of the between-combination variation explained, `span`, level means), `metrics` (key, label, unit, `kind` log/linear, `better`, hint) and `warnings`. Closed runs only; see *Sweep analysis* in EXPERIMENTS.md |
| `GET /api/analysis/methods` | Method catalogue and parameter schema |
| `POST /api/analysis/jobs`, `GET /api/analysis/jobs/{job_id}` | Submit / poll analysis |
| `GET /api/experiments/{batch_id}/analyses[/{result_id}]` | List / read saved results |

Assets are served `no-store`; refresh an open tab after a host update.

## Priors

A distance prior stores an expected separation; a position prior computes `distance(node_a, node_b)` from two
`(x, y, z)` points in metres. Each applied prior has an immutable revision, uncertainty, note and timestamp.
It affects subsequent samples only and resets the 20-residual rolling window.
`residual_m = corrected_m − expected_m`. Priors are in memory (reset on host restart).

## Storage

Everything under `data/sessions/` is git-ignored. Manifests are replaced atomically and marked complete at close.

```text
data/sessions/<session-id>/               manifest.json telemetry.ndjson priors.ndjson radio.ndjson [cir.ndjson]
data/sessions/experiments/<batch-id>/     manifest.json, intervals.ndjson, runs/<session-id>/ (same files), analyses/<result-id>.json
data/sessions/calibrations/<id>.json      intent, input samples, method, parameters, readback, outcome
```

- `telemetry.ndjson`: parsed range records plus recorded expected distance/prior revision. Not a lossless debug-byte capture.
- `radio.ndjson`: radio snapshots and before/applied/failed/cancelled events, including each board's `boot` and `fw`.
- `cir.ndjson`: raw CIR windows (only when `CIR` was enabled); the manifest gets `cir_count`. Windows between runs are dropped.
- `intervals.ndjson`: samples outside a run, tagged with `phase`; excluded from run analysis.
- Batch manifest: batch settings, prior, TX/RX radio config, per-run state, `direction`, `swaps`,
  `direction_summaries`, `direction_offset_m` (forward − reverse bias). Unfinished batches reopen as `interrupted`.
  Batches started by a sweep also hold `sweep` (`sweep_id`, `index`, `total`) and are named `<name> [i/n] <settings>`.
- Saved analysis JSON: recipe, source SHA-256, run states, prior revisions, `analysis_version`, library versions, seed.
- Calibration file with status `applying` after a crash means unconfirmed, not success.
- Replay uses compact range fields with the *current* prior; saved-batch analysis uses the recorded expected values.

Buffers: host keeps 300 samples for reconnect snapshots, the browser up to 2000 for display. Neither truncates
recordings or analysis.

## Calibration maths

Equal-four-register method: `delta_dtu = round(error_m / (2·c·DWT_TIME_UNITS))`, `c = 299702547 m/s`,
`DWT_TIME_UNITS = 1/(499.2e6·128) s`; 1 DTU on all four registers ≈ 9.38 mm of pair range. Positive bias
raises all four registers, negative lowers them. This calibrates a pair offset, not per-board delays.
Apply is blocked when raw and corrected ranges differ (would bake an empirical correction into the timestamps),
when the capture is stale (>30 s without fresh samples), incomplete, reset/reconnected, or already applied.
The existing radio transaction checks the captured baseline before writing, verifies both boards, and restores
per-board delays on recovery.
