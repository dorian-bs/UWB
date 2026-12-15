# Experiments and Analysis

How to collect data, what the analysis computes, and how to read radio parameters.
Commands and UI: [../README.md](../README.md). Formats: [REFERENCE.md](REFERENCE.md).

## Measurement protocol

Record conditions at acquisition time; the host does not collect all of this. Put it in lab notes:
measured distance and instrument uncertainty, LOS/obstruction (identity, thickness, position), antenna
orientation/mounting, radio settings, firmware commits, environment, run duration.

Use independent repeat sessions, not one long mixed recording.

| Experiment | Design | Purpose |
| --- | --- | --- |
| Static LOS | Several distances and orientations, ≥3 independently restarted sessions per condition | Antenna-delay calibration, bias/variance, outliers, temporal stability |
| Static NLOS | Matched LOS before/after; one material at a time | Material-specific bias/variance, diagnostic sensitivity |
| LOS/NLOS transitions | Independently timestamped insertion/removal, both directions | Change-point accuracy, temporal coherence |
| Dynamic geometry | Repeatable motion with independent reference | Separate model lag from radio noise |
| Generalisation | Change room, mounting, day; seal sessions from model selection | Robustness to deployment shift |

Quality gates before interpreting results: ≥3 restarted sessions per condition; diagnostics coverage ≥95 % in
accepted samples; check malformed-line rate per run. Batches do not reset physical conditions or prove run
independence. Ground truth needs a stated instrument and uncertainty; an operator-entered prior is only a prior.

## Analysis methods

Every method uses all eligible individual samples of the selected runs (including an open run), never run means
or the 2000-sample display buffer. Each job freezes input file byte lengths and hashes them. One background worker
handles jobs (one replaceable pending job). Residual = `raw_m` or `corrected_m` minus the expected value recorded with
each sample; invalid/no-reference/non-finite samples are excluded with counts; no outliers are trimmed; prior
uncertainty is not subtracted. Modes: `cumulative` (default, includes open runs) and `full` (closed runs only, saved
with provenance). The old `live` mode and `window_size` are rejected.

| Method | Semantics |
| --- | --- |
| Statistics | Count, signed bias, sample std (`ddof=1`), RMSE, P95 absolute error (linear interpolation); per-direction bias/std and forward−reverse offset |
| Distribution | Density histogram + one ML fit chosen by the user: Gaussian, GMM (1–6 components; fixed seed, 5 inits, ≤500 iterations, covariance reg `1e-10 m²`), automatic GMM size (smallest mixture whose BIC isn't beaten by >2), shifted log-normal, Student-t, Laplace, skew-normal, or best-AIC. Reports mean log-likelihood, AIC, BIC, KS distance and a model comparison. Constant data is flagged |
| Spectrum | Pooled PSD density (m²/Hz) with 95 % band, per-run lines (≤60), noise floor, spectrogram, autocorrelation, tone metrics |

GMM components are descriptive, not verified LOS/NLOS classes; AIC/BIC are exploratory, not held-out performance.
The demo varies geometry and is not stationary noise ground truth.

### Spectrum details

- Pools every recorded run of the batch regardless of scope; weights by sample count; windows never cross run
  (or direction-block) boundaries. Sample frequency comes from the median device-time delta, not the requested rate.
- Window = `min(256, max(32, longest_run // 2))` samples, so a run still recording never changes the frequency
  grid; runs shorter than a window are left out with a warning. Bin width = `fs / segment`.
- Regular timing (increasing time, consecutive sequences, every delta within 5 % of the medians): Hann, half
  overlap, constant detrend (Welch). Gaps/jitter/mixed cadence: time windows of `segment/fs`, half-window hop,
  ≥0.6·segment samples, each Hann-tapered and mean-subtracted, Lomb-Scargle at real timestamps, scaled as a
  one-sided PSD (`2·P·n / (fs·Σw²)`). No interpolation, gap compression or concatenation.
- Confidence band: chi-square with ≈1.89 degrees of freedom per window.
- Unavailable (explicit reason): resets/duplicate sequences, non-increasing clocks, <32 eligible samples per run,
  no common frequency band.
- Metrics: dominant tone (Hz), excess over median floor (dB), power share within ±2 bins, share of windows with a
  >12 dB peak, tone wander (std of per-window peak frequency; "no tone" with <3 tonal windows), spectral flatness,
  lag-1/2 autocorrelation, per-run tones and a lag 1–5 whiteness check.
- Autocorrelation: each stretch (run, initiator board, expected distance) is centred and correlated on its own;
  pairs samples exactly `lag` sequence numbers apart; lags 1–20 dense then geometric to 2000; limits ±1.96/√N;
  optional running-mean high-pass window removes slow drift.

### Batch comparison (A vs B)

Uses all runs of both batches (run range/exclusions disabled). Adds residual-metric deltas (B − A) and overlaid
histograms/fits (`Auto` lets each batch pick its best model). Spectra are interpolated onto the coarser common grid
and shown as an overlay and a B/A dB ratio; the grey band is the 95 % range from estimation noise alone,
`1.96·(10/ln10)·sqrt(2/(1.89·nA) + 2/(1.89·nB))` dB (≈5 % of bins fall outside by chance). A band table gives power
in mm². Spectrograms share one colour scale (each is dB over its own median: compares structure, not absolute
power). The autocorrelation overlay tests each lag with `|ρB − ρA| > 1.96·sqrt(1/nA + 1/nB)`.

### Sweep analysis

The *Sweep analysis* panel compares the combinations of one sweep (`/api/sweeps/{id}/analysis`, closed runs
only). Per combination, residuals are taken against the prior; each run, or stretch between direction swaps or
prior changes, is centred on its own mean for the within-run figures.

| Metric | Meaning |
| --- | --- |
| σ within run | pooled standard deviation inside runs: the noise of one reading |
| **1 s precision** | σ × √(τ / observed rate): what one second of averaging leaves. τ is the integrated autocorrelation time (Geyer's initial positive sequence). It puts 1 Hz and 40 Hz combinations, correlated and white noise, and lossy links on one scale. It ignores bias and run-to-run drift, which averaging cannot remove |
| RMSE, bias | total error against the prior, and its mean (signed) |
| Run-to-run | standard deviation of the per-run mean residual: repeatability of the bias (needs ≥ 2 runs) |
| Outliers | share of readings beyond 5 robust σ (1.4826 × MAD) from their stretch median |
| Yield, RX power | recorded over expected samples; mean received power (record v4, blank before) |

Combinations whose ranking value differs from the best by less than 1.96 × the combined relative standard error
(≈ 1/√(2·ESS), for the σ-type metrics) are shown as tied. The *main effect* of a setting is the share of the
between-combination variation (sum of squares of log σ, or of the raw value for bias and yield) explained by its
level means; with a handful of combinations it points at what to test next and is not a significance test. Bias
and RMSE are only comparable when every combination had the same expected distance (the panel warns otherwise).

## Radio and sampling parameters

The panel changes physical DW3000 settings on both boards. Noise and bias are measured outcomes, not settings.
The effects below are engineering expectations, **not measured on these boards**; validate on hardware and respect
RF limits. Settings apply to both boards and are volatile except for the flash-saved last `SET`.

| Parameter | Values | Boot default |
| --- | --- | --- |
| Requested rate | 0.1–50 Hz (`period_ms = round(1000/Hz)`) | 1 Hz |
| Channel | 5 (≈6.49 GHz) or 9 (≈7.99 GHz) | 9 |
| Preamble | 64, 128, 256, 512, 1024 symbols | 128 |
| Data rate | 850 kbps or 6.8 Mbps | 6.8 Mbps |
| TX power | 7 presets, raw register | board's own value |

**Rate.** Controls when the initiator starts an exchange; a distance exists only after a complete exchange.
Measured on USB: 100 % exchange success and ≥97 % yield down to 20 ms; 15 ms 96 %, 10 ms 85 % (period stretch, not
lost exchanges). ESP32/UART is complete only to ~20 Hz (≈ 14 Hz with the ~750-byte v4 records). Preamble length does not change the achievable rate
(20 and 50 Hz gave 95–100 % for every preamble). Higher rates resolve faster change but add airtime/logging load and
give correlated rather than independent samples. *Observed rate* = `(n−1)/(last−first arrival)` over the latest ≤100
arrivals within 30 s; shown beside the requested rate; windows restart on any radio change. It is a host-arrival
estimate, not a packet-loss percentage.

**Jitter.** A fixed cadence can alias periodic ranging error (e.g. crystal beat) into a slow tone at higher rates.
Random timing (±`jitter_ms`, mean rate unchanged) turns it into ordinary noise. Real spacing is not logged; use host
arrival time or `seq`.

**Channel.** Changes attenuation, penetration, multipath and antenna response; neither is universally "more accurate".
Delays are not recalibrated automatically.

**Preamble.** Symbol count, not metres or an averaging window. Longer helps weak-link acquisition at the cost of
airtime (paid several times per DS-TWR exchange); it does not remove multipath/NLOS bias. Firmware derives the PAC
(64→4, 128→8, 256→16, 512/1024→32) and SFD timeout automatically.

**Data rate.** Payload bit rate, not measurements per second. Firmware pairs 850 kbps with the 16-symbol DW SFD and
6.8 Mbps with the 8-symbol 802.15.4a SFD. A lower rate is not automatically more accurate.

### TX power register

Raw DW3000 `TX_POWER`: one byte per section (STS, SHR, PHR, data); bits 1:0 coarse gain, bits 7:2 fine gain. The
presets repeat one byte, taken from the driver's channel-9 table at indices 0, 12, …, 72 (0.25 dB each):

| Preset | `0xFEFEFEFE` | `0x9E9E9E9E` | `0x85858585` | `0x4A4A4A4A` | `0x3D3D3D3D` | `0x48484848` | `0x30303030` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Nominal | 0 dB | −3 | −6 | −9 | −12 | −15 | −18 |

Relative and nominal, **not calibrated dBm** (the driver also switches PLL bias at low indices, which this write
doesn't). A larger hex value does not reliably mean more power. Check the actual level with `rx_power_dbm` (record v4: it includes the receiver's gain step; before that it could not follow TX power). A board on
another value (e.g. firmware default `0xA0A0A0A0`) shows an empty selection. Too much received power can saturate the
receiver and bias range; a reliable link can still give wrong distances. Don't sweep arbitrary register values.

### Reading the displayed values

| Readout | Meaning |
| --- | --- |
| Raw / corrected range | DS-TWR distance before / after the firmware correction (equal when none is active) |
| Expected | Operator prior, not a measurement |
| Residual | `corrected − expected` |
| RX power / first-path power | Received levels in dBm, corrected for the receiver's gain step (record v4; `--` for older firmware). Absolute to a few dB at best: compare relatively |
| RX − first-path gap | `RX power − first-path power`, always ≥ 0, valid for every record version. Larger = weaker direct path (multipath / NLOS) |
| Rolling bias / spread | Mean / population std of the latest **20** residuals (a count, not a time: ~20 s at 1 Hz, ~2 s at 10 Hz). Prior changes reset it; radio changes don't, so mix configurations for 20 samples |

Low spread with a large residual is precise but inaccurate. Display rounding to 1 mm does not imply mm accuracy.

### Comparing settings

1. Fix boards, antennas, orientation, environment; measure the distance and set a prior with uncertainty.
2. Baseline: 1 Hz, channel 9, preamble 128, 6.8 Mbps, the board's read-back TX power.
3. Change one parameter at a time (e.g. preambles 128/256/512 before varying rate).
4. Equal-duration intervals with a declared settling exclusion; alternate or randomise condition order.
5. Compare bias, spread, absolute-error tails, outliers, achieved rate, counters. Report duration *and* sample count;
   inspect temporal correlation.
6. Repeat on independent sessions and matched LOS/NLOS; keep calibration and evaluation data separate.

Packet success, a smoother line or smaller rolling spread alone does not show better accuracy.

## Data-quality checks

Inspect counts and plots before trusting a recording: required fields/units, unique `(board, boot, seq)` (the `boot`
id exists from record v3; a changed id inside a run means a reboot and fails the notebook gates), gaps,
duplicates, reordering, monotonic device time, expected vs received count, unambiguous prior intervals. Declare
exclusion rules before evaluating and report counts by reason. Flag, never silently delete, out-of-bounds values.

## Validation rules (if modelling)

- Adjacent samples are correlated: **no random row-level splits** for headline results. Fit on whole sessions, tune on
  distinct validation sessions, test on unopened sessions (ideally another room/day). Bootstrap **by session**.
- Baselines to beat: ranging: no correction, global Gaussian bias/variance, distance-binned Gaussian, causal
  median/MAD. LOS/NLOS: majority class, causal residual/variance threshold, change-point detector, small logistic
  regression.
- Report: counts, signed bias by condition/distance, MAE/RMSE, P95/P99 absolute error, NLL and interval coverage if
  probabilistic, corrected-residual autocorrelation; for classification per-class P/R/F1, balanced accuracy, AUPRC,
  transition delay, false alarms/min.
- Past-only inputs for any live prediction; never write predictions into raw telemetry.
- Candidate models (AR/state space, HMM, GP, change point, trees, temporal NN) are options; justify any step beyond a
  simple baseline with independent data and residual diagnostics. `notebooks/06_noise_models.ipynb` implements a
  leave-one-batch-out scoreboard.

## Offline noise characterisation

The numbered notebooks in `notebooks/` (code in `notebooks/uwbnoise/`, map in [CODEMAP.md](CODEMAP.md)) apply these
rules to recorded batches: the independent unit is one direction segment of one run, tests resample whole units,
effects must beat the A/A floor of replicate batches, models are scored on held-out batches. Label conditions by
typing `key=value` tags in the batch notes (e.g. `d=1.5 tx_yaw=90 obstacle=wood mount=3`). Findings so far and the
planned campaign: [NOISE_CAMPAIGN.md](NOISE_CAMPAIGN.md).
