# UWB Ranging Lab

Measure and model noise in DW3000 ultra-wideband (UWB) ranging. Two STM32 + DW3000 nodes do
double-sided two-way ranging (DS-TWR); a Python host records, plots, replays and analyses the
residuals in a browser dashboard. An optional ESP32 bridges the telemetry over Wi-Fi.

```
DW3000 ──SPI──> STM32F405 ──USB CDC──────────────────────┐
                    └─UART3/115200─> ESP32-S3 ─TCP:3333──┴─> Python host ──> browser UI
                                                              └─> data/sessions/*.ndjson
```

Plain Python/HTML/CSS/JS: no frontend build step, no database. Where things live:
[docs/CODEMAP.md](docs/CODEMAP.md).

## 1. Setup (no hardware needed)

Requires Python **3.11+**. Optional for the full test suite: Node.js 18+ and a C compiler.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e './host[dev]'
make demo          # synthetic live data  -> http://127.0.0.1:8000
make replay        # committed sample session with a simulated NLOS stretch
```

Stop with `Ctrl+C`. `make verify` runs lint + all tests; run it before finishing a change.

On a new Mac, `make setup` installs everything including the firmware toolchains (Homebrew,
Arm GNU 14.3.rel1, ESP-IDF v5.5.5); `make check` reports what is missing.

## 2. Hardware setup

1. **Wi-Fi bridge (optional).** `make esp-config` (menu **UWB bridge configuration**: SSID, password,
   TCP port; stored in the untracked `sdkconfig`), then `make esp-flash`. Quit the monitor with `Ctrl+]`.
2. **STM32 boards.** `make build`, then put both boards in USB DFU mode (hold BOOT, tap RESET,
   release BOOT) and run `make stm-flash`. TX/RX is only the *boot* role; roles can be swapped at
   runtime, so either image can go on either board. Single board / ST-Link:
   `epuck-stm32-main/scripts/stm32_flash.sh TxDebug|RxDebug`.
3. **Local notes.** `cp docs/LAB_NOTES.example.md LAB_NOTES.md` (git-ignored). Keep IP addresses and
   `/dev/cu.*` paths there, never in tracked files.

Firmware builds and flashing are never part of `make verify`.

## 3. Run the dashboard on hardware

Find ports with `ls /dev/cu.usbmodem*`. Hardware sources need explicit addresses.

```bash
bash scripts/run_dashboard.sh --source dual-serial --serial-port "$UWB_TX_USB" --responder-port "$UWB_RX_USB"
bash scripts/run_dashboard.sh --source serial --serial-port "$UWB_TX_USB"       # one board, no radio control
bash scripts/run_dashboard.sh --source tcp --tcp-host "$UWB_BRIDGE_HOST"         # ESP32 bridge, port 3333
bash scripts/run_dashboard.sh --source replay --replay-file data/sessions/<id>/telemetry.ndjson
```

`UWB_TCP_HOST`, `UWB_SERIAL_PORT`, `UWB_RESPONDER_PORT` work as flag defaults. `.venv/bin/uwb-lab --help`
lists all options. The server binds to `127.0.0.1:8000`.

| Source | Radio control, calibration apply, swap | Notes |
| --- | --- | --- |
| `demo`, `replay` | no | no boards needed |
| `tcp` | no | one trusted client, no auth; complete only up to ~14 Hz (v4 records are ~750 bytes on the 115200-baud UART) |
| `serial` | no | one board |
| `dual-serial` | **yes** | the full-featured mode; carries every sample |

## 4. Using the dashboard

**Prior and residuals.** Open **Geometry prior** and enter a measured distance, or two 3D positions (m),
plus uncertainty/note. `residual = corrected_m − expected_m` (positive = overestimate). Applying a
prior affects later samples only. Rolling bias/spread use the last 20 residuals and reset on a new prior.

**Plots.** Each plot picks raw/corrected/expected distance and residual/bias/spread (plus RX power,
first-path power and gap in dB; the powers need record v4, the gap works for every record), with auto or manual axes. **Pause view**, **Last N samples** and plot
size only change the display. Optional live **spectrogram** and **autocorrelation** panels run in the
browser. Display preferences persist per browser; **Reset display** restores defaults.

**Recording.** **Recording** starts/stops a named manual session (`data/sessions/<id>/`).
Raw values are never modified.

**Radio / sampling** (`dual-serial` only). Rate 0.1–50 Hz, channel 5/9, preamble 64–1024, data rate
850 k / 6.8 M, TX power preset, optional random timing jitter. **Apply to both boards** pauses both,
applies, reads back, resumes RX before TX, and rolls back on failure. Settings are volatile except
that each successful apply is saved to STM32 flash and restored at boot. **Swap TX/RX** exchanges roles.

**Experiments (repeated runs).** In **Experiment setup** choose name, run duration, run count, interval,
optional start delay, manual start (each run waits for **Next run**), and direction swaps per run
(−1 off, 0 alternate direction between runs, odd = evenly spaced swaps within a run). **Start batch**
snapshots and locks prior/radio/manual recording until the batch ends. The host owns the schedule:
closing the browser does not stop it. Stop, disconnect or shutdown keeps incomplete runs marked as such.

**Noise analysis.** Pick a batch and methods below the plots: statistics, histogram with a distribution
fit (Gaussian, GMM fixed/auto, log-normal, Student-t, Laplace, skew-normal, or best-AIC), spectrum
(PSD, spectrogram, autocorrelation). Options: raw vs corrected residual, run range / excluded runs,
**Compare with** a second batch (residual deltas, overlaid histograms, spectrum ratio),
`split_directions`, and **Recompute full closed dataset** to save a result with provenance.
Details: [docs/EXPERIMENTS.md](docs/EXPERIMENTS.md).

**Antenna-delay calibration.** Fix the boards at an accurately measured LOS distance, enter distance,
tolerance and sample count, **Start capture**, review the proposed delays, then **Apply evaluated delays
to both boards** (`dual-serial` only). It calibrates a *pair offset*, validate at other distances.
One DTU on all four registers ≈ 9.38 mm. Audits go to `data/sessions/calibrations/<id>.json`.

## 5. Data

```
data/sessions/<id>/                      manual recording: manifest.json telemetry.ndjson priors.ndjson radio.ndjson
data/sessions/experiments/<batch>/       manifest.json intervals.ndjson runs/<id>/{same four files} analyses/<result>.json
data/sessions/calibrations/<id>.json     calibration audits
data/fixtures/sample_session.ndjson      synthetic fixture used by `make replay`
data/loss_probe/                         `make probe-loss` outputs
```

`data/sessions/` is git-ignored. Restart a recording after any board reboot (radio revisions reset on boot).

## 6. Commands

| Command | Purpose |
| --- | --- |
| `make verify` | lint + all tests |
| `make test` / `make lint` / `make fmt` | tests / ruff check / ruff format + autofix |
| `make demo` / `make replay` | dashboard on synthetic / fixture data |
| `make notebooks` | re-run the noise-characterisation notebooks (`notebooks/00`–`07`, `03a`) on the recorded batches |
| `make probe-loss` | sample-loss matrix over two USB boards (dashboard stopped) |
| `make build`, `make esp-config`, `make esp-build`, `make esp-flash`, `make stm-flash` | firmware (toolchains/boards needed) |

## 7. Limits to know about

- Default ranging period is 1 s; the host allows up to 50 Hz (≥97 % yield on USB). ESP32/TCP is complete only to ~14 Hz.
- Only the current initiator emits range telemetry.
- Priors are in memory and reset on host restart (revisions are saved while recording).
- Recordings keep parsed range records, not raw debug bytes or upstream losses. Record v3 added a boot id per board and the control ACK reports the firmware build (`fw`), both stored in `radio.ndjson`.
- **Flash both boards with the same firmware** (`make stm-flash` does): the REPORT frame carries the responder's diagnostics in a versioned extension, and a pair of different firmware versions records none of them (the range itself still works).
- The ESP32 bridge accepts one unauthenticated client: trusted lab network only.
- Random-jitter timing and `ROLE` swapping are implemented and unit-tested; validate them on hardware before relying on them.

## Docs

| File | Contents |
| --- | --- |
| [docs/CODEMAP.md](docs/CODEMAP.md) | Every part of the repo: purpose, structure, where to change what |
| [docs/REFERENCE.md](docs/REFERENCE.md) | Telemetry schema, USB control protocol, HTTP API, storage formats |
| [docs/EXPERIMENTS.md](docs/EXPERIMENTS.md) | Measurement protocol, analysis semantics, radio parameters, validation rules |
| [docs/NOISE_CAMPAIGN.md](docs/NOISE_CAMPAIGN.md) | Noise findings, planned experiments, recording protocol for the notebooks |
| [docs/LITERATURE.md](docs/LITERATURE.md) | Bibliography |
| [CLAUDE.md](CLAUDE.md) | Brief for AI coding agents |
