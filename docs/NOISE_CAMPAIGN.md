# Noise characterisation: findings so far and the data campaign

What the rig2 data (positioning system in use from 2026-11-30) has shown, what it cannot show yet, and the
experiments that will answer the open questions. Each experiment names the notebook that analyses it;
`notebooks/07_campaign_planning.ipynb` turns this list into randomised schedules with the exact batch name and notes
to type in the dashboard. Measurement rules that apply everywhere are in [EXPERIMENTS.md](EXPERIMENTS.md).

## Baseline data (2026-11-30)

Six completed batches × 10 runs × 60 s at 1.000 m, channel 9, preamble 512, 6.8 Mbps, TX `0x85858585` (−6 dB),
40 Hz: no jitter / 3 ms jitter / 3 ms jitter with 3 in-run swaps, each recorded twice back-to-back
(138 k samples). Numbers below come from the notebooks run on that selection.

| # | Finding | Notebook | Strength / caveat |
| --- | --- | --- | --- |
| 1 | σ ≈ 22–23 mm (single direction), 20 mm in 15 s swap segments; near-Gaussian, mild positive skew (0.1–0.6), no heavy tails, no sample beyond 8 MAD-σ | 02 §1–2 | Robust |
| 2 | **First-path sub-tap phase** (`fp_phase`, fractional part of `ipatov_fp_index`) drives a deterministic error: bias swings ≈ ±20 mm over one CIR tap, σ varies 10–25 mm with it. Three harmonics per curve suffice. Cross-validated by batch it removes 37–38 % of the variance of no-swap runs (28 % over all batches) | 03 §3 | Robust in-session; curve identical across replicates (39–43 mm peak-to-peak); mechanism in finding 12 |
| 3 | The phase curve is **smaller in swap batches** (23 mm board 1, 16 mm board 2) than in no-swap batches (40 mm). Explained: the three receptions' phases are locked by `2 ToF + e·da`, so the *apparent* curve changes with the crystal offset (2.3 vs 2.8 ppm, moved by the warm-up after each swap); the per-reception curve does not change | 03a §2.1 | Explained and predicted per batch on the 2026-11 batches (r = 0.99); the lock itself is verified on the v3 batches; E3 tests the predicted oscillation |
| 4 | Fixed 25 ms period → near-constant phase step per exchange → lag-1 ACF −0.19, every unit non-white, error power pushed to high frequency. 3 ms jitter spreads the step uniformly → white | 03 §4, 02 §3–4 | Robust |
| 5 | After phase correction, `fp_gap_db` (median within-unit ρ = −0.36) and `fp_level_db` (+0.22; the first-path level before the receiver gain step) still predict the error inside every unit | 03 §5 | Robust |
| 6 | Best held-out model (conditions + phase + diagnostics): residual σ **16.9 mm** vs 22.0 mm raw, calibrated (90 % coverage 0.90), +0.33 nats/sample over a global model | 06 §1–2 | Six batches, one distance: says nothing yet about other geometries |
| 7 | A role swap starts a thermal transient: crystal offset moves ≈ 0.3 ppm over 10–15 s, bias drifts several mm/min and σ is higher in the first seconds of a segment | 02 §6, 03 §2 | Robust; exclude 15 s after every run start that follows a swap |
| 8 | Direction asymmetry: reverse − forward = −2.4 mm (−1.4 mm phase-corrected) → antenna-delay mismatch between the boards | 04 | Credible within session |
| 9 | Jitter "effect" on bias (+3.2 mm) is **confounded**: the received level (before the gain step; the same step in both sessions, else it would jump by 6 dB) moved 0.22 dB between the 09:40 and 10:30 sessions, so the setup or temperature changed | 04 §4 | Not attributable to jitter |
| 10 | Back-to-back replicates agree to ≤ 0.6 mm bias and ≤ 1.7 % σ (between-batch SD 0.2 mm) | 04 §1, 07 §1 | **Lower bound**: re-mounting / another day not measured yet |
| 11 | The responder's POLL and FINAL receptions weigh ≈ 35 % and 15 % of the range, the logged ANSWER reception 50 %. Their first-path diagnostics are logged from v3 (in v2 the phases were readable from the low 6 bits of `da` and `rb`: their terms add ≈ 6 mm RMS, not the ≈ 11 mm estimated before, and are *tied* to the ANSWER phase). Their leading-edge shape counts in proportion to their weight: finding 13 | 03 §1, 03a §1, §3 | v3 batches of 2026-12-15; E0 checks the fields on the current firmware |
| 12 | **Pixel locking**: the sub-tap part of every RX timestamp is the first-path phase, the leading-edge estimator is biased as a function of it, and that bias is readable from the *histogram* of the phase (`P − CDF(P)`, no ground truth). The implied curve has the shape of the measured one (r = 0.996) and a parameter-free three-reception correction brings σ from 22.3 to 17.5 mm (other sessions 21.0 → 18.3); a running histogram of the last 300 exchanges is enough | 03a §2, §4 | Robust at preamble 512, −6 … −9 dB, two sessions (2026-11). In the v3 grid (finding 13; 0.9 m, preamble 128 / 256 / 512 × 0 / −6 / −12 dB) the table has the physical scale (×0.97 pooled, 0.6–1.2 per configuration) but the bias is 16 / 22 mm peak-to-peak per reception at weight 1 (board 1 / 2; 44–52 mm in 2026-11) and the correction removes only 3 % of the variance: it is contained in the edge shape of finding 13 |
| 13 | **The shape of the leading edge of the three receptions** predicts most of the error. One polynomial function per receiving board of `log F2/F1`, `log F3/F2` and `fp_gap_db` (all gain-free), summed over the three receptions with their range weights, takes the within-batch σ from **25.3 to 10.9 mm** (81 % of the variance) held out by batch, the same 9–13 mm in every one of nine preamble × TX power configurations (raw 20–31 mm). The ANSWER alone gives 17.9 mm, + POLL 12.1 mm: the responder's receptions remove most of what the ANSWER's leave. One function per (board, reception) is no better than a shared one; leaving a whole preamble length or TX power out gives 11.6 mm; the phase tables add nothing on top. It corrects the fluctuation, not the level of a batch | 03a §3–4 | 13 v3 batches of 2026-12-15, one distance (0.9 m), clean line of sight, receiver gain step not recorded (only ratios and the gap are used). Distances, NLOS, other channels untested: E4 / E9 / E10 |

### Finding 2 in detail: the first-path phase error

- **What is logged.** For every exchange the initiator reads the CIR diagnostics of the ANSWER frame it received.
  `ipatov_fp_index` is the detected first-path position in 1/64 CIR tap (1 tap = 1.0016 ns ≈ 30 cm of path).
  `fp_tap = index // 64` is the integer tap, `fp_phase = (index % 64) / 64` the position *between* two taps.
- **What the data shows.** Mean error vs `fp_phase` is a smooth curve: ≈ +15 mm at phase 0, a minimum of ≈ −20 mm at
  0.25, back up to ≈ +15 mm at 0.95 (peak-to-peak 39–43 mm for board 1 initiating, no swap; RMS of the phase term
  ≈ 14 mm against a total σ of 22–23 mm). σ also depends on the phase (10 mm near 0.3–0.4, 25 mm near 0 and 1). The
  integer tap carries no such effect (taps 735–743 hold 99.9 % of samples, bias within ±3 mm; the rare tap 744 has
  +35 mm).
- **Mechanism (03a §2).** The receiver places the leading edge between two CIR samples; such an estimate is biased as a
  function of the sub-tap position (pixel locking), so the reported phases pile up at preferred values: the histogram of
  `fp_phase` is not flat (2.2× uniform at 0.03, 0.55× at 0.5) with or without jitter. Because the true position is uniform
  (the crystals beat), the bias at phase `P` is `P − CDF(P)`; this has the shape of the measured error curve (r = 0.996) with
  no fitted parameter. The curve seen against the ANSWER phase is the *sum* of the three receptions' curves, which is why its
  size changes (finding 3).
- **Why it is correctable.** `fp_phase` is recorded with the same exchange, so the term can be subtracted per sample
  with a stored curve (3 harmonics per curve are enough; K = 4–6 add < 0.001 nats). Cross-validated by batch
  (curve learnt on the other batches), held-out residual σ goes 21.9 → 18.5 mm over all batches (variance −28 %) and
  23 → 18 mm in no-swap batches (variance −37 %). Curves of replicate batches overlap to within ~2 mm, so one stored
  curve per receiver is reusable. The no-ground-truth alternative of finding 12 does as well or better and has no per-batch validity limit.
- **Why fixed-rate sampling makes it look like noise structure.** The phase step between consecutive exchanges is
  nearly constant at fixed period (the boards' clocks free-run relative to the 25 ms schedule), so the phase
  rotates and the phase term becomes a deterministic oscillation sampled at a fixed step: lag-1 ACF −0.19, power at
  high frequency. With 3 ms jitter the step is spread over the full circle, the same term becomes white (lag-1 ≈ 0,
  flatness 0.997).
- **Limits.** (a) Only 1.0 m, one mounting, one channel/power: the curve may depend on received power or on the
  time of flight modulo a tap (E4–E6); the fine sweep E5 tests the latter. (b) The curve differs with the receiver:
  board 2 as initiator is ≈ 16 mm peak-to-peak against ≈ 23 mm for board 1 in the same swap batches (different locks, 03a §2.1), so one curve per
  initiating board is used (`PHASE_BY`). (c) It is ~2× smaller in swap batches than in no-swap batches for the same
  board: explained by the lock between the receptions (finding 3). (d) A curve against the ANSWER phase alone is only
  valid for the crystal offset and distance it was measured at; 03a's per-reception correction does not have that limit.

### Finding 11 in detail: the responder's receptions, and why they are readable

DS-TWR combines six timestamps: poll TX (A), poll RX (B), answer TX (B), answer RX (A), final TX (A), final RX (B),
with `ra = t4−t1`, `rb = t6−t3`, `da = t3−t2`, `db = t5−t4` and `ToF = (ra·rb − da·db) / (ra+rb+da+db)`. TX
timestamps are scheduled by the chip, the **three receptions** carry the leading-edge estimation error. An error
`e` on a reception changes the range by `c·w·e` with `w` from the partial derivatives of that formula
(`physics.rx_timestamp_weights`, values at the logged intervals):

| Reception | Where | Weight `w` | Diagnostics logged (v2) | Phase readable from v2 |
| --- | --- | --- | --- | --- |
| ANSWER RX (t4) | initiator (A) | 0.500 | yes (`ipatov_*`, `fp_*`, `rx_power_dbm`) | `fp_index mod 64` |
| POLL RX (t2) | responder (B) | 0.346 | no | `(−da) mod 64`, up to a constant |
| FINAL RX (t6) | responder (B) | 0.154 | no | `rb mod 64`, up to a constant |

The weights sum to 1. What 03a showed on the 2026-11 batches, with the phases decoded from the intervals:

1. The earlier estimate ("the same phase term on the responder's receptions with independent phases would add ≈ 11 mm
   RMS, a third of the residual variance") assumed independence, and the phases are *not* independent. `ra − da = 2 ToF + e·da`
   and `rb − db = 2 ToF − e·db` (`e` = crystal offset) are also the sums of two reception phases, so the POLL and FINAL
   phases follow from the ANSWER phase, `2 ToF` and `e`. Measured with the decoded phases, the terms are 9.0 (ANSWER),
   5.3 (POLL) and 2.4 mm RMS (FINAL), the responder part 6.5 mm RMS, and the three add to 13.8 mm in the no-swap batches (8.7 mm
   in the swap batches, where `e` differs).
2. A curve measured against the ANSWER phase only therefore absorbs the other two receptions at one particular lock position
   `2 ToF + e·da`: 1 ppm moves it by 1.3 tap and 1 cm by 0.07 tap. It is not transferable across crystal offsets or distances
   (the predicted amplitude oscillates with a 15 cm period, E4/E5), while per-reception tables are.
3. The remaining residual (≈ 17–18 mm) is not the invisible responder half. The corrected error is still related to the
   leading-edge shape (`F1–F3`, `fp_gap_db`, powers; finding 5 and 03a §3), which for the responder is only available in v3.
4. The crystal-offset terms are handled differently: DS-TWR cancels a constant offset to first order; the offset
   itself is only weakly related to the error (median within-unit Spearman ρ = +0.09 raw, +0.15 after the phase
   correction), consistent with shared warm-up drift (finding 7) rather than a direct bias.

### Finding 12 in detail: pixel locking and the parameter-free correction (03a §2)

*Numbers of this section are the 2026-11 analysis, with the phases decoded from the intervals and one table per (board, reception); 03a now uses the logged phases and one table per receiving board (the three receptions have the same table, r ≥ 0.997).*

- **Where the phase lives.** `(ra − fp_index) mod 64` is one constant per board (up to 8-DTU steps that follow the crystal
  offset: the receiver's clock compensation), `(ra + db) mod 512 = 0` always: the sub-tap part of a reception timestamp *is* the
  first-path phase. The error follows the first-path phase, not the compensated timestamp (held-out σ 18.64 vs 18.86 mm).
- **The recipe.** Per (receiving board, reception) build the histogram of the phase; the position that would make it uniform is
  its CDF `F`; the timestamp bias at `P` is `P − F(P)` taps and the range term `0.30 m · w · (P − F(P))`. Ground truth is not used
  and the table is blind to the unknown constant of the decoded responder phases. Synthetic check with known bias and receiver
  noise: exact recovery (`phase.toy_pixel_locking`, tested).
- **Results (held out, σ inside a batch).** Main (rig2, 1.00 m): raw 22.3 mm → supervised ANSWER curve 18.6 → three-reception
  equalisation 17.5 (tables from other batches 17.6, causal running histogram 17.6). Other sessions (preamble 512): 21.0 → 18.3.
  Predicted peak-to-peak of the apparent ANSWER curve per (batch, board) against measured: r = 0.99 (ANSWER only: 0.31).
  Lag-1 autocorrelation of fixed-period units −0.13 → 0.00. History: 100 exchanges already remove most, 300 reach the batch value.
- **Limits.** Scale of the physical table against the data (1 = exact): 0.90–1.04 main, 0.73–1.00 other preamble-512 sessions,
  0.2–0.7 for preamble 128 and one −3 dB batch (which gets worse). Distances other than 0.79–1.17 m, other channels and
  NLOS are untested. The decoded POLL/FINAL phases are smeared for board 1 as responder (swap batches only), which v3's exact
  `fp_index` removes.
- **Headroom.** The three leading-edge amplitudes (`F1–F3`, ANSWER reception) predict the error better than the phase does:
  held out 14.3 mm against 18.9 mm for the phase alone, 14.8 mm for a two-number lookup on `(log F2/F1, log F3/F2)`. Measured at
  1.00 m only. Models fed the phases of all three receptions together with the crystal offset reach 9 mm by computing `2 ToF`,
  i.e. the (constant) distance: a leak that fails at the first distance change.

### Finding 13 in detail: the leading-edge shape (03a §3–4)

- **Why the shape.** `F1–F3` are the amplitudes of the three CIR samples *at the detected edge*: if the edge is placed early or late the
  window is not centred on the pulse, so the ratios `log F2/F1`, `log F3/F2` tell how wrong the placement is, which the sub-tap phase only
  summarises. `fp_gap_db` (total minus first-path level) adds what the channel puts behind the first path. The gain step cancels in all three,
  so records without it can be used. The detected index is not a feature: nothing in the model is a timestamp.
- **Model.** `err = offset(batch) + Σ_k w_k · g_board(x_k, y_k, gap_k)` over the ANSWER, POLL and FINAL receptions: `phase.EdgeModel`, a
  polynomial of degree 4 (34 coefficients per receiving board), fitted within batches (batch offsets removed from errors *and* features), always
  scored on batches it did not learn from (`phase.add_edge_corrected`).
- **Results (13 v3 batches, 2026-12-15, residual σ inside a batch).** raw 25.3 mm; phase tables (three receptions, no ground truth) 24.9;
  supervised phase curves 24.7–25.0; edge shape: ANSWER only 17.9, + POLL 12.1, all three 10.9 (degree 1 / 2 / 3: 17.2 / 13.5 / 11.4). One function per
  (board, reception) 11.0; the phase tables on top 12.1 (nothing gained). Leave one preamble length out 11.6, one TX power out 11.6. After the
  correction σ is 9–13 mm in every configuration, the residual is nearly white (lag-1 +0.07) and barely follows the die temperatures
  or the crystal offset inside a run (|r| ≤ 0.06).
- **Limits.** One distance, clean line of sight, one mounting. The term has no level of its own: the σ of the batch means goes from 12.5 to 16.4 mm if the
  term is subtracted as is, so a live correction removes only the fluctuation around the recent mean of the term (03a §5). The polynomial is clipped at
  ±4 standard deviations of each feature. The first-path gap is derived from raw fields, so it follows the host's current level formula.


### Other numbers worth keeping (all from the 2026-11-30 selection)

| Topic | Value | Notebook |
| --- | --- | --- |
| Error σ per condition (unit median) | no jitter 22.4 mm; 3 ms jitter 23.5 mm; swap batches 20.1 mm (forward) / 19.6 mm (reverse) | 02 §1 |
| Bias per condition | −2.6 mm (no jitter), +0.6 mm (3 ms jitter), +2.6 / +0.3 mm (swap, forward / reverse) | 02 §1 |
| Tail weight | P99 abs. deviation / σ = 2.6–2.7 (Gaussian 2.58); excess kurtosis −0.4 … +0.3 | 02 §2 |
| Best in-sample family | skew-normal / shifted log-normal beat the Gaussian by ΔAIC 100–1700, but held out the gain is only +0.02 nats/sample; Student-t never beats the Gaussian (ν→∞). 0.1 mm quantisation inflates sharp likelihood gaps | 02 §2 |
| Effective samples | ESS/N ≈ 1.0 (3 ms jitter, no swap), 1.27 (no jitter, anti-correlated), 0.4–0.7 inside swap segments | 02 §3 |
| White floor (PSD) | 4.2–5.1 mm/√Hz; no tone above +5 dB; low-frequency rise only in swap segments (drift) | 02 §4 |
| Allan deviation | falls as 1/√τ to ≈ 16 samples (≈ 0.4 s, 5 mm); swap batches flatten at ≈ 3.7 mm for 64 samples, no-swap ones reach 1.2–1.4 mm at 256 samples | 02 §5 |
| Drift inside units | no-swap units: median 0.4 / −0.3 mm/min, 0–5 % significant; swap segments: SD of slopes 20–27 mm/min, 25–28 % significant | 02 §6 |
| Variance split | within unit 20–23 mm; between units 0.4–0.8 mm; between back-to-back batches 0.0–0.3 mm | 02 §7 |
| Crystal offset | +2.8 ppm (board 1 initiating) / −2.1 … −2.4 ppm (board 2), settling over ≈ 15 s after a swap | 03 §2 |
| Received power / path | Received level −83.0 dB at 1 m **before the receiver gain step** (the absolute power is unknown: the step was not recorded before v4); `fp_gap_db` +7.5 dB (the first analysis printed −4.5 dB because the first-path amplitudes were not scaled by 1/4); level differs 0.56 dB between directions | 03, 04 §4 |
| Diagnostics after phase correction | within-unit ρ with error: `fp_gap_db` −0.36, `fp_level_db` +0.22, `ipatov_f3` −0.20, `ipatov_f1/f2` +0.18, `clock_ppm` +0.15, `rx_level_db` −0.10; `cia_diag1` and `fp_tap` ≈ 0 | 03 §5 |
| Scoreboard (leave-one-batch-out, mean log-lik, residual σ) | global t 2.39 / 22.0 mm; conditions only 2.40 / 22.0 mm; phase 2.62 / 18.4 mm; conditions + phase 2.64 / 18.4 mm; + diagnostics 2.72 / 16.9 mm (all coverage 0.90–0.91). Condition labels alone add nothing: all batches share one geometry | 06 §1 |
| Simulator | conditional simulator reproduces σ (ratio 0.99) and ACF; shape KS 0.04 (small but detectable at 23 k samples); generative (random phase walk) simulator σ ratio 0.89, so a phase-only model underestimates the spread that diagnostics explain | 06 §4 |
| Power planning | 2 mm bias shift ≈ 5 batches/condition, 1 mm ≈ 17; 5 % σ change 3 batches, 3 % 6 (between-batch SD planned at 1 mm) | 07 §2 |
| Dry-run check of the pipeline | on synthetic sweeps with known truth, notebook 05 recovered the bias slope (6.03 vs 6.00 mm/m) and the quadrature σ law | 05 |

## Open questions → experiments

| Exp | Question | Design (each batch: settings of the experiment form) | Batches · time | Analyse in |
| --- | --- | --- | --- | --- |
| **E0** v4 validation | Does record v4 work on the boards (fields, temperatures, boot ids, responder phase, CIR, gain steps) and does it keep the yield? | 1.0 m reference, 2 batches × 3 runs × 75 s, `swaps_per_run=0`, `cir=20` | 2 · 0.2 h | 00 §5, 03 §2.1, §3.6, §7 |
| **E1** remount floor | How different is a *re-mounted* or *next-day* repeat? (the real A/A floor every claim is held to) | 1.0 m reference, 6 batches: boards removed and re-placed before each, 3 one day + 3 another; 6 runs × 75 s, `swaps_per_run=0` | 6 · 1.0 h | 04 §1, 07 §1 |
| **E2** warm-up / long run | Warm-up curve of bias and clock; Allan deviation to 10³ s | Cold boards, start recording immediately: 1 run × 40 min, no swap; twice (two days) | 2 · 1.4 h | 02 §5–6, 03 §2 |
| **E3** swap transient | Profile of the post-swap transient; does the phase curve shrink with swaps because of it? | 5 runs × 240 s, `swaps_per_run=3` (60 s segments); twice | 2 · 0.7 h | 02 §6, 03 §2–3 |
| **E4** distance | bias(d) (scale + offset), σ(d) law, path-loss exponent, phase curve vs d | 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 4, 5 m × 3 blocks, 1 m reference opening each block; 6 runs × 75 s | 27 · 4.5 h | 05 (`SWEEP="distance_m"`), 04, 06 (`NUM=["distance_m"]`), 03a §3–4 (does the edge model keep its gain at other distances?) |
| **E5** sub-tap fine sweep | Do the phase tables and the edge model stay valid when the distance moves by fractions of a tap (period ≈ 15 cm), where the lock of 03a §2.1 shifts the responder phases? mm-level linearity of the rig | 0.90 → 1.20 m in 2 cm steps × 2 blocks; 3 runs × 75 s | 32 · 3.2 h | 05 §2 + §5, 03a §2–4 (the corrections should not care; a single-phase curve should) |
| **E6** TX power | σ vs received power (link budget, needs record v4 for the absolute power); saturation bias at high power | 7 presets 0 … −18 dB × 3 blocks at 1 m | 21 · 3.0 h | 05 (`SWEEP="tx_power_db"`), 04, 03a §4.2 (edge model and phase tables vs power) |
| **E7** preamble / data rate / channel | One parameter at a time vs the 512-symbol reference | preamble 64, 128, 256, 1024; 850 kbps; channel 5 (changes antenna delay: compare σ and shape, not bias) × 3 blocks | 21 · 3.0 h | 04, 05 (`SWEEP="preamble"`), 03a §4.2 (per preamble) |
| **E8** rate × jitter | Phase dynamics and tones without the time confounding of finding 9 | 10/20/40 Hz × jitter 0/3 ms, interleaved, × 3 blocks | 18 · 2.6 h | 03 §4, 02 §4, 04 |
| **E9** yaw | Antenna pattern: TX yaw and RX yaw separately (0–180°), re-mounted each batch | 9 orientations × 3 blocks at 1 m (repeat at 2 m if time) | 27 · 3.9 h | 04, 05 (`SWEEP="tx_yaw_deg"`) |
| **E10** NLOS | Bias/σ/shape per material and position; which diagnostic detects it | wood, plastic, metal, human body, cardboard × mid / near RX, LOS reference opening each block | 22 · 3.2 h | 04 (`REFERENCES={"obstacle": "none"}`), 03 §5 |
| **E11** new room | Sealed test: do models trained on the lab generalise? | 0.5, 1, 2, 4 m in another room / day × 2 blocks. **Never used to choose a model**; score only | 8 · 1.3 h | 06 |

≈ 28 h of recording in total. Suggested order: **E0 right after flashing** (a flash with `make stm-flash` also restarts both boards, so it doubles as the
cold start for E2 if you record immediately), **E2 first thing on a cold morning**, then E1 (spread over two days)
and E3/E8 (cheap, answer questions 3, 4, 7, 9), then E4 and E5 (they define the distance law and test the
phase-curve hypothesis), then E6/E7, E9, E10, and E11 last.

Sample sizes come from notebook 07 §2 (two conditions, α = 5 %, power 80 %, 5 units per batch, between-batch
SD planned at 1 mm until E1 measures it): a 2 mm bias shift needs ≈ 5 batches per condition, 1 mm ≈ 17; a 5 % σ
change needs 3 batches, 3 % needs 6. More runs per batch barely help: only more independent batches beat the
between-batch term. Re-run notebook 07 after E1 to replace the planning assumption with the measured floor.

## Recording protocol

1. **Reference configuration** unless the experiment varies it: channel 9, preamble 512, 6.8 Mbps,
   TX `0x85858585`, 40 Hz, jitter 3 ms. Power the boards ≥ 15 min before recording (except E2).
2. **Batch form**: name and notes exactly as in the notebook 07 schedule. Notes carry `key=value` tags
   (`d=1.5 rig=rig2 exp=E4 mount=3 tx_yaw=90 obstacle=wood obst_pos=mid env=room2 temp=21.5`) that notebook 00
   turns into columns. `d` is the true distance from the positioning system; also set the prior to it.
   Unknown keys become new factor columns, so a new factor needs no code change.
3. **Order**: follow the randomised blocks; never record all batches of one condition consecutively (finding 9).
4. **Direction**: `swaps_per_run=0` (alternate direction per run) with 75 s runs; the analysis drops the first
   15 s (`SETTLE_S = 15`) of every run.
5. **Mounting**: E1 and E9 re-mount before every batch; note `mount=<n>`. Otherwise do not touch the boards inside
   a block.
6. A board reboot resets radio revisions: restart the batch. Note room temperature (`temp=`) when it changes.
7. After each session run `make notebooks` (or notebook 00 alone): fix labels in `notebooks/conditions.csv`, set
   `include=False` for anything that went wrong (say why in `comment`).

## Telemetry improvements (implemented, to validate on the boards)

All four changes from the analysis are in the firmware, the host and the notebooks (record `v` 3, wire format in
[REFERENCE.md](REFERENCE.md)). They compile with the Arm toolchain and pass the native tests, **but have not run on
real boards yet**: treat the first recording as a validation (E0) before using any of it.

| Improvement | Firmware | Host | Notebooks |
| --- | --- | --- | --- |
| **Responder first-path data** (finding 11): POLL and FINAL CIA diagnostics (`pl_*`, `fn_*`) of the responder, returned in a 45-byte REPORT extension. It gives the exact phases of the responder's receptions and their `F1–F3` shape and gap, which 03a's edge model uses (finding 13) | read after the ANSWER is scheduled (POLL) / before the REPORT is built (FINAL); `qorvo_telemetry.c` | parsed and bounded, derived `pl_/fn_` power metrics | `data.py` columns `pl_fp_phase`, `w_*_rx`; `models.ReceiverPhaseModel` fits one curve per receiving board over all three receptions; 03 §3.6; `phase.phase_bins` reads the logged `fp_index`; `phase.EdgeModel` fits one function of the leading-edge shape per receiving board over all three receptions |
| **Receiver gain step** of every reception (`ipatov_dgc`, `pl_dgc`, `fn_dgc`; record v4): the registers behind the power metrics are read after the receiver's digital gain control, so without the step the received level does not follow the signal (a −12 dB TX power change showed as a few tenths of a dB) and the first-path level was 12 dB too high | `dwt_get_dgcdecision()` next to every diagnostics read; REPORT extension v2 | `rx_power_dbm` / `fp_power_dbm` derived with `+ 6·D` and `F/4`; `None` before v4; the sweep analysis derives them again from the raw fields | `physics.receive_levels`: `rx_level_db` / `fp_level_db` (all records, same gain step only) next to `rx_power_dbm` / `fp_power_dbm` (v4); 03/03a/06 use the levels, 05 §4 the absolute power |
| **Die temperature** of both boards | `dwt_readtempvbat` at most once a second, only while the radio is idle (initiator before each POLL, responder after the REPORT) | `temp_init_c`, `temp_resp_c` | per-board `temp_b1_c`, `temp_b2_c`; 03 §2.1; temperature as a diagnostic in 04 |
| **Boot id and firmware build id** | `boot` in every record and ACK (chip UID + timing noise, seeded at the first host command); `fw` = `git describe` + configure time | `boot_changes` in `/api/status` and batch health; `boot`/`fw` in snapshots | quality gate `reboots`; 00 §5 lists firmware and boots per batch |
| **CIR window** around the first path every N-th exchange (off by default) | 32 raw accumulator samples read after the FINAL is scheduled; `CIR <N>` command | `POST /api/radio/cir`, `cir.ndjson` per run | `data.load_cir`, `physics.cir_features`; 03 §7; `cir=N` tag in 07's schedules |

Costs and caveats: record lines grow from ~450 to ~750 bytes (UART/ESP32 path ≈ 14 records/s, USB unaffected);
**flash both boards with the same firmware** (a REPORT extension of another version is skipped: no responder diagnostics); the CIR read adds SPI traffic in
the ANSWER interrupt only on the 1-in-N exchanges where it is enabled; the die temperature has a few °C absolute
accuracy (use differences).

### Validating the firmware on the boards (do this first, ≈ 30 min)

1. `make stm-flash` (both boards, same build). Start the dashboard and `GET` both boards: `/api/status` →
   `radio.boards.*.state` must show a different `boot` on each board and the same `fw` (`<git>@<yymmddHHMM>`).
2. Record E0 (`d=1.0`, two batches of 3 runs, `cir=20` in the notes after `POST /api/radio/cir {"every": 20}`).
3. Notebook 00 §5: `v3 %` = 100 for the new batches, `gain_step` present (`ipatov_dgc` 0–7), one boot per board and run, plausible temperatures (20–60 °C,
   the initiator a few degrees warmer than the responder after minutes). The yield of exchanges must equal the
   pre-v3 yield (≥ 99 % at 40 Hz on USB): if exchanges fail now, the REPORT length or the extra SPI reads are the
   suspects (`DIAG` counters `reply_lat_max_us`, `compute_failed`).
4. Notebook 03a §1 on the E0 batches: the sub-tap part of the timestamps (`(−da) mod 64`, `rb mod 64`) must equal the logged responder phases
   (`pl_`/`fn_fp_index mod 64`) up to one offset per board and the 8-DTU clock steps; 03a §4 then gives the held-out gain of the edge model on the new
   batches. If the logged phases do not match the timestamps, 03a §2.1's locks and finding 12 need rechecking before the firmware correction is used.
5. Gain step: record 0 dB and −12 dB at the same position. `ipatov_dgc` must rise
   as TX power falls and `rx_power_dbm` must drop by roughly the TX step (≈ 12 dB; the 0.2–0.7 dB seen in the 15 Dec sweep was the
   uncorrected level). If the gain step stays constant and the level does not move, the TX power does not reach the air:
   check the register read-back and that both boards received it.
6. Notebook 03 §7: windows present, `first_tap` ≈ `fp_index/64 − 8`, profile peaks near the first path. If the
   CIR read ever costs an exchange (yield drops when `cir=20` is on), turn it off (`{"every": 0}`) and report.

## How the notebooks use new data

`00` inventory and labels → `01` look at a batch → `02` noise anatomy → `03` mechanisms (phase curve, diagnostics) → `03a` the first-path error in depth (phase bias, leading-edge shape model)
→ `04` matched contrasts for categorical factors / `05` response laws for swept factors → `06` rescore the
models (set `SAVE_SCOREBOARD = True` to keep the history) → `07` update the plan with the measured variance.
Every notebook selects data with `SINCE / RIG / NAME_CONTAINS` and picks up new factors automatically through
`data.varying_factors`.
