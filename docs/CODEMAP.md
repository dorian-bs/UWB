# Code Map

Where everything is, what it is for, and how it is structured. Protocol/schema detail is in
[REFERENCE.md](REFERENCE.md); experiment and analysis semantics in [EXPERIMENTS.md](EXPERIMENTS.md).

## Goal and vocabulary

Characterise DW3000 UWB ranging noise: bias, variance, temporal structure, LOS/NLOS effects.
Two-node DS-TWR, Python-first analysis on the host. Out of scope: multi-anchor localisation,
robot control, learned models on the MCU.

| Term | Meaning |
| --- | --- |
| Initiator / responder | Starts an exchange and computes the range / answers. Only the initiator emits range telemetry |
| Direction | `forward` while the board that booted as initiator still initiates, else `reverse` |
| Raw / corrected range | `raw_m` is the DS-TWR result, never overwritten. `corrected_m` is the firmware's range after its configured correction |
| Prior | Operator-supplied expected distance (or two positions) with uncertainty and a revision ID. Not ground truth |
| Residual | `corrected_m` (or `raw_m`) minus the expected distance stored with the sample |
| Session | One uninterrupted recording with a manifest |
| Run / batch | A timed session inside a scheduled batch (one experiment, one prior) |
| DTU | DW3000 time unit, ≈15.65 ps; also the unit of antenna-delay registers |

## Ownership rules

- **STM32** = radio timing and raw measurement. **ESP32** = dumb transport. **Host** = recording, priors,
  corrections, analysis, UI. Do not move analysis onto an MCU.
- **Raw data is immutable.** Corrections create new fields/files and name the prior/config revision.
- **Changing the range record** means editing firmware and `parse_range_line()` together, bumping `v`,
  updating [REFERENCE.md](REFERENCE.md) and fixtures. Adding a field is safe; removing/renaming is not.
- New parsers, analysis or UI behaviour get a hardware-free test on a synthetic/recorded line.
- Keep STM32 edits in `main.c` inside `/* USER CODE BEGIN … END */`.

## Repository layout

| Path | What it is |
| --- | --- |
| `host/uwb_lab/` | Python package: acquisition, priors, recording, experiments, analysis, API |
| `host/uwb_lab/static/` | Browser UI (plain HTML/CSS/JS) |
| `host/tests/` | Hardware-free tests (pytest, Node, native C) |
| `epuck-stm32-main/` | STM32F405 firmware (CubeMX project + Qorvo DW3000 driver) |
| `epuck-esp32-main/` | ESP32-S3 UART↔TCP bridge (ESP-IDF) |
| `scripts/` | Thin setup/build/flash/run wrappers |
| `notebooks/` | Noise-modelling notebooks (need `host[notebook]`) |
| `plotting/` | One-off comparison plot scripts for specific recorded batches |
| `data/` | `fixtures/` (committed), `sessions/` (ignored recordings), `loss_probe/` |
| `docs/` | This documentation |
| `archive/` | Old firmware copies. Git-ignored. Do not edit or cite |

`LAB_NOTES.md` (git-ignored, template `docs/LAB_NOTES.example.md`) holds machine-specific IPs and serial paths.

## Host package: `host/uwb_lab/`

Installed editable into `.venv`; edits apply without reinstall. Entry point `uwb-lab` → `__main__.py`.

| Module | Purpose | Key contents |
| --- | --- | --- |
| `__main__.py` | CLI: parses `--source/--tcp-host/--serial-port/--responder-port/--replay-file/--host/--port`, sets `UWB_*` env vars, runs uvicorn | `main()` |
| `app.py` | FastAPI app, module-level `runtime`, acquisition sources, all HTTP/WS routes | `Runtime` (state, `ingest()`, `status()`, direction swap, operation lock), `demo_source/tcp_source/serial_source/replay_source`, `acquisition_loop`, `dual_serial_acquisition`, route functions |
| `core.py` | Parsing, priors, per-sample state, recording | `parse_range_line`, `parse_diag_line`, `derive_diagnostics` (RX/first-path power, gap), `make_prior`/`Prior`, `LabState` (rolling window, 300-sample buffer, `add_line`), `SessionRecorder` (manifest, telemetry/priors/radio ndjson), `write_json_atomic` |
| `radio.py` | USB control of the boards and radio coordination | `RadioConfig` (validation), `SerialBoard` (framing, request-ID matching, ACKs), `RadioControl` (`apply`, `swap_roles`, `apply_calibration`, pause/set/verify/resume, rollback, `radio.ndjson` events), `SampleRate`, `ExchangeQuality` |
| `experiments.py` | Host-scheduled batches | `BatchInput`, `BatchRunner` (run/interval state machine, direction swaps, manifests, `supervise()`), yield helpers |
| `analysis.py` | Request/result models and numerics | `AnalysisRequest`, `AnalysisResult` and friends, `describe`, `direction_metrics`, `distribution_fit` (+GMM), `pooled_power_spectrum` (Welch / Lomb-Scargle, spectrogram, ACF) |
| `analysis_jobs.py` | Background analysis | `AnalysisService`: frozen file snapshots + hashes, one worker, one replaceable pending job, saved results (`ANALYSIS_VERSION = "noise-8"`) |
| `calibration.py` | Antenna-delay assistant | `CalibrationCapture`: dual-USB capture, evaluation, apply, audit files |
| `loss_probe.py` | Sample-loss investigation CLI (`make probe-loss`) | Drives firmware `DIAG` flags over two USB ports |
| `noise_data.py` | Notebook loader: batches → pandas, quality gates | `load_batches`, `load_samples`, `build_dataset`, `quality_gates` |
| `noise_stats.py` | Run-level stats for comparing datasets (cluster permutation/bootstrap, ESS, Allan deviation, family comparison) | numpy/scipy only |
| `noise_models.py` | Baseline noise models, leave-one-batch-out scoreboard, generative sampler | `LookupModel`, `ParametricModel`, `scoreboard`, `simulate_runs` |

The last three modules serve `notebooks/uwb_noise_modelling.ipynb`, not the dashboard.

### Data flow

`source` yields text lines → `Runtime.ingest()` → `parse_range_line()` → `LabState.add_line()` (prior,
residual, rolling stats, direction, rate/quality) → fan-out to: WebSocket clients, `SessionRecorder`
(manual), `BatchRunner.record_sample()` (batch), `CalibrationCapture.observe()`. Non-JSON lines are
counted/ignored. Analysis reads the recorded files, never the live buffer.

### Concurrency and locks

`app.py` holds module-level `runtime` (tests swap it via `conftest.py`). `Runtime.operation_lock`
serialises radio apply, calibration, and batch start. Prior/radio/manual-recording are locked during
batches and calibration. Serial writes/recovery finish before locks release, even on cancellation.

## Browser UI: `host/uwb_lab/static/`

No build step; scripts are plain globals served by explicit routes in `app.py` with `no-store`.
**A new JS/CSS file needs a route in `app.py` and a `<script>` tag in `index.html`.**

| File | Purpose |
| --- | --- |
| `index.html` | All panels and controls |
| `app.css` | Styling |
| `app.js` | Plot engine (`SERIES` definitions), WebSocket client, status/health, prior, recording, radio, calibration panels, preferences |
| `experiments.js` | Experiment setup panel: payload building, swap spacing, countdown/progress, lock state |
| `analysis.js` | Analysis setup, job submit/poll, result cards, batch comparison, preference validation/migration |
| `spectrogram.js` | Live sliding-window non-uniform DFT spectrogram (client-side) |
| `live_acf.js` | Live autocorrelation, pairs samples by sequence lag (client-side) |

Preferences live in `localStorage` with versioned keys (e.g. `uwb-lab-live-acf-v1`).

## Firmware

### STM32: `epuck-stm32-main/`

| Path | Purpose |
| --- | --- |
| `ThirdParty/qorvo_dw3/platform/qorvo_port.c` | **Main file.** Radio config, DS-TWR state machine (POLL/ANSWER/FINAL/REPORT), range maths, TX scheduling (DWT cycle counter, jitter), antenna delays, IRQ callbacks, link watchdog, diag counters, JSON range output |
| `…/platform/qorvo_control.c/.h`, `qorvo_usb_control.c` | `UWB <id> …` command parsing and ACKs (parsed in the main loop, not in USB callbacks) |
| `…/platform/qorvo_radio_control.c/.h` | Radio state struct, preamble/PAC/SFD/PG-delay derivation |
| `…/platform/qorvo_settings.c` | Persist radio settings in flash sector 11 (0x080E0000, magic + checksum) |
| `…/platform/qorvo_log.c/.h` | 4 KB log ring drained by the main loop; JSON range lines get priority; USB and UART sinks |
| `…/platform/qorvo_irq.c`, `qorvo_spi.c`, `qorvo_sleep.c`, `qorvo_platform.h` | DW3000 IRQ/SPI/delay glue |
| `Core/Src/main.c` | CubeMX startup and main loop; project code only inside `USER CODE` blocks |
| `USB_DEVICE/`, `Drivers/`, `Middlewares/`, `startup_*.s`, `*.ld`, `EPuck_STM32.ioc` | CubeMX/HAL generated |
| `CMakeLists.txt`, `CMakePresets.json` | Presets `TxDebug` / `RxDebug` choose the *boot* role |
| `scripts/stm32_build.sh`, `stm32_flash.sh`, `stm32_flash_usb_dfu[_both].sh`, `stm32_toolchain_env.sh` | Build/flash helpers |

Behaviour that matters when editing: the DW3000 IRQ is level-high but EXTI is edge-triggered, so
`qorvo_irq_service()` re-runs `dwt_isr()` while the pin is high and `qorvo_link_watchdog()` recovers
stuck IRQ / TX exchange / idle RX. The UART to the ESP32 is lossy by design (whole lines, skipped while
busy); USB CDC gets everything. Per-exchange narration text is off unless `DIAG 8`. Antenna delays are
preserved across `SET`.

### ESP32: `epuck-esp32-main/`

`main/main.c`: UART1 (TX GPIO 43, RX GPIO 44, 115200) ↔ one TCP client (default port 3333), Wi-Fi
station, activity LED. `main/Kconfig.projbuild` defines the **UWB bridge configuration** menu; credentials
live in the untracked `sdkconfig`. Transport only.

## Tests: `host/tests/`

Run with `make test`. Fully hardware-free.

| File | Covers |
| --- | --- |
| `test_core.py` | Parser, priors, `LabState`, recorder |
| `test_app.py`, `test_cli.py` | Routes/smoke tests (TestClient, demo source), CLI argument rules |
| `test_radio.py` | Fake boards: framing, ACK matching, coordination, rollback, swap, rate/quality |
| `test_experiments.py`, `test_experiment_api.py` | Batch scheduling, directions, persistence, API |
| `test_analysis.py`, `test_analysis_jobs.py` | Numerics, snapshots/hashes, worker behaviour |
| `test_calibration.py` | Capture, evaluation, apply, audit |
| `test_noise_stats.py`, `test_loss_probe.py` | Notebook statistics, probe summaries |
| `display.test.cjs`, `experiment_analysis.test.cjs` (run by `test_display.py`) | Browser logic under Node's built-in runner |
| `test_firmware_control.py` + `firmware/*.c`, `firmware/stubs/` | Compile and run real firmware control/log/radio code natively (skipped without a C compiler) |

`conftest.py` provides a `client` fixture with a fresh `Runtime` in a temp dir.

## Scripts and build

| File | Purpose |
| --- | --- |
| `Makefile` | Entry points; `make help` lists them |
| `scripts/setup_macos.sh` / `check_setup.sh` | Install / verify tools (macOS + Homebrew) |
| `scripts/run_dashboard.sh` | Wrapper for `uwb-lab`; with no args auto-detects two STM32 ports (`--swap` flips roles) |
| `scripts/build_firmware.sh` | Builds both STM32 roles and the ESP32 firmware |
| `scripts/esp32.sh` | Sources ESP-IDF and runs `idf.py` in `epuck-esp32-main/` |
| `host/pyproject.toml` | Dependencies, extras `dev` / `notebook`, ruff (line length 110, py311) and pytest config |

## Analysis notebooks and plots

- `notebooks/uwb_noise_modelling.ipynb`: staged modelling (noise anatomy, A/A floor, factor effects with
  run-level tests, distribution shape, diagnostics, model scoreboard, generative sampler). Condition
  labels in `notebooks/conditions.csv`. `uwb_noise_discovery.ipynb` is the earlier exploration.
  Install with `pip install -e "host[notebook]"`.
- `plotting/*.py`: scripts that read recorded batches and write PNGs (`noise_vs_distance.py`,
  `compare_base_repeat.py`, `compare_confirmation_toaster.py`). Batch-specific; read-only on data.

## Where to change what

| Task | Touch |
| --- | --- |
| Add a field to the range record | `qorvo_port.c` (JSON printf) → `core.py` `parse_range_line` → `REFERENCE.md` → fixtures/tests; bump `v` if breaking |
| Add a derived per-sample value (host-side) | `core.py` (`derive_diagnostics`/`LabState`) → series in `app.js` `SERIES` → test |
| New radio parameter | `qorvo_radio_control.*`, `qorvo_control.c` (command), `qorvo_settings.c` (persist) → `radio.py` `RadioConfig`/`device_values` → `app.js` + `index.html` → `test_radio.py`, firmware tests |
| New USB command | `qorvo_control.c` + `qorvo_port.c` → `SerialBoard.command` in `radio.py` → `REFERENCE.md` |
| New analysis method | `analysis.py` (compute + result shape) → `analysis_jobs.py` (dispatch, bump `ANALYSIS_VERSION`) → `analysis.js` (card) → tests |
| New HTTP endpoint | `app.py` route + pydantic model → test in `test_app.py`/`test_experiment_api.py` → `REFERENCE.md` |
| New experiment setting | `BatchInput` + `BatchRunner` → `experiments.js` + `index.html` → manifest docs |
| New browser panel/script | `static/` file + route in `app.py` + `<script>` in `index.html` |
| Change ranging rate limits | Firmware `SET` bounds and host `RadioConfig` guard (20–10000 ms) — measure yield first (`make probe-loss`) |
