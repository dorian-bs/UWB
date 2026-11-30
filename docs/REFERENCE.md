# Reference: Contracts and Formats

Interfaces that cross component boundaries. Code layout: [CODEMAP.md](CODEMAP.md).

## Range telemetry (STM32 → host)

The initiator emits one UTF-8 JSON line per successful exchange, mixed with human-readable debug text.
The host ignores lines it cannot parse and counts malformed JSON-like lines. Emitted in
`epuck-stm32-main/ThirdParty/qorvo_dw3/platform/qorvo_port.c` (search `\"type\":\"range\"`), parsed by
`parse_range_line()` in `host/uwb_lab/core.py`.

```json
{"type":"range","v":2,"board":1,"peer":2,"seq":42,"time_ms":41000,"raw_m":2.1234,"corrected_m":2.1012,"valid":true,"radio_revision":5,"ipatov_power":123456,"ipatov_f1":1000,"ipatov_f2":2000,"ipatov_f3":3000,"ipatov_fp_index":512,"ipatov_accum_count":128,"cia_diag1":42,"ra_dtu":1000000,"rb_dtu":1100000,"da_dtu":900000,"db_dtu":950000}
```

| Field | Meaning |
| --- | --- |
| `v` | Schema version. 1 (core fields only) is still accepted; 2 adds the diagnostics |
| `board`, `peer` | Initiator and responder IDs |
| `seq`, `time_ms` | Initiator sequence counter and device time (ms). Each initiator has its own clock/`seq` |
| `raw_m`, `corrected_m` | Metres. `raw_m` is never overwritten |
| `valid` | Exchange completed |
| `radio_revision` | uint32 identifying the active radio configuration; resets on boot |
| `ipatov_*`, `cia_diag1` | DW3000 CIA diagnostics, taken from the ANSWER frame (the only measured frame the initiator receives) |
| `ra_dtu`, `rb_dtu`, `da_dtu`, `db_dtu` | DS-TWR round-trip (Ra, Rb) and reply (Da, Db) intervals in DTU (optional). `ToF = (Ra·Rb − Da·Db)/(Ra+Rb+Da+Db)` recomputes the range offline |

The host validates bounded, finite values and adds a UTC timestamp. For v2 it derives (raw fields untouched),
with `N = ipatov_accum_count`:

- `rx_power_dbm = 10·log10(ipatov_power·2^21 / N²) − 121.7`
- `fp_power_dbm = 10·log10((f1²+f2²+f3²) / N²) − 121.7`
- `fp_gap_db = rx_power_dbm − fp_power_dbm`. Growing gap = weak direct path (rule of thumb: >6 dB suspicious, >10 dB likely NLOS)

121.7 dB is the manual's constant for 64 MHz PRF, assumed not read; compare values relatively.

Host-added, plot-only fields: `expected_m`, `residual_m`, `rolling_bias_m`, `rolling_std_m`, `direction`,
sample rate and requested rate. Recordings keep the raw record plus the prior-derived values at record time.

**Changing this record:** edit both sides together, bump `v`, update this file and the fixtures.

### Diag line (USB CDC only)

After `DIAG` is enabled the board prints `{"type":"diag","v":1,...}` once per second: tick/wall time,
polls, ISR duty, reply latency, timeouts, `log_drop`/`log_drop_json`, `cdc_drop`/`cdc_drop_json`,
`uart_skip`/`uart_skip_json`, watchdog counters `wdg_irq`/`wdg_rx`/`wdg_tx`. The host keeps the latest in
`LabState.last_diag`; diag lines are never samples. `/api/status` also reports `stalled` (connected but no
range record for 5 s) and `recent_ignored` (last five non-JSON lines).

## USB radio control (host ↔ STM32, protocol v1)

Newline-framed ASCII, decimal integers, uint32 request ID. Parsed in the STM32 main loop.

```text
UWB <id> GET
UWB <id> PAUSE
UWB <id> SET <revision> <period_ms> <channel> <preamble> <data_rate> <tx_power> [<tx_ant_dly> <rx_ant_dly> [<jitter_ms>]]
UWB <id> RESUME
UWB <id> ROLE <TX|RX>
UWB <id> DIAG <flags 0-15|OFF>
```

Replies are matched by request ID and include board state; rejections add `error`:

```json
{"type":"control","v":1,"id":42,"ok":true,"board":1,"role":"tx","revision":1,"period_ms":200,"channel":9,"preamble":128,"data_rate":6800,"tx_power":2694881440,"running":false}
```

| Setting | Values |
| --- | --- |
| `SET` | Board must be paused. Firmware period 10–10000 ms; host guard 20–10000 ms (50 Hz) |
| channel / preamble / data rate | 5 or 9 / 64, 128, 256, 512, 1024 / 850 or 6800 kbps |
| `tx_power` | Raw uint32 `TX_POWER` register; host accepts only seven presets (see [EXPERIMENTS.md](EXPERIMENTS.md#tx-power-register)) |
| `tx_ant_dly`, `rx_ant_dly` | 0–65535 DTU. Short `SET` forms keep the current delays. GET/ACK reports them; absence = old firmware (calibration apply disabled) |
| `jitter_ms` | 0–50, `jitter_ms + 10 ≤ period_ms`. TX waits `period_ms ± U(jitter_ms)` before each poll. GET/ACK reports it; absence = old firmware |
| `ROLE` | Switches a paused board between initiator and responder at runtime |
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
| `POST /api/direction/swap` | Swap initiator/responder (demo flips a flag) |
| `POST /api/calibration/start`, `/stop`, `/apply` | Capture, stop, apply a completed capture by ID (no browser-supplied registers) |
| `POST /api/experiments/start`, `/next`, `/stop` | Batch scheduling; `next` releases a run waiting under `manual_start` |
| `GET /api/experiments`, `/api/experiments/{batch_id}` | Saved batches / run summaries |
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
data/sessions/<session-id>/               manifest.json telemetry.ndjson priors.ndjson radio.ndjson
data/sessions/experiments/<batch-id>/     manifest.json, intervals.ndjson, runs/<session-id>/ (same four files), analyses/<result-id>.json
data/sessions/calibrations/<id>.json      intent, input samples, method, parameters, readback, outcome
```

- `telemetry.ndjson`: parsed range records plus recorded expected distance/prior revision. Not a lossless debug-byte capture.
- `radio.ndjson`: radio snapshots and before/applied/failed/cancelled events.
- `intervals.ndjson`: samples outside a run, tagged with `phase`; excluded from run analysis.
- Batch manifest: batch settings, prior, TX/RX radio config, per-run state, `direction`, `swaps`,
  `direction_summaries`, `direction_offset_m` (forward − reverse bias). Unfinished batches reopen as `interrupted`.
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
