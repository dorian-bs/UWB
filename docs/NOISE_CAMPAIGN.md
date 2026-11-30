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
| 2 | **First-path sub-tap phase** (`fp_phase`, fractional part of `ipatov_fp_index`) drives a deterministic error: bias swings ≈ ±20 mm over one CIR tap, σ varies 10–25 mm with it. Three harmonics per curve suffice. Cross-validated by batch it removes 37–38 % of the variance of no-swap runs (28 % over all batches) | 03 §3 | Robust in-session; curve identical across replicates (39–43 mm peak-to-peak) |
| 3 | The phase curve is **smaller in swap batches** (23 mm board 1, 16 mm board 2) than in no-swap batches (40 mm). Not explained yet; candidates: thermal/clock transient after swaps, interaction with the responder's own phase | 03 §3.3–3.4 | Open question (E3, E5) |
| 4 | Fixed 25 ms period → near-constant phase step per exchange → lag-1 ACF −0.19, every unit non-white, error power pushed to high frequency. 3 ms jitter spreads the step uniformly → white | 03 §4, 02 §3–4 | Robust |
| 5 | After phase correction, `fp_gap_db` (median within-unit ρ = −0.36) and `fp_power_dbm` (+0.22) still predict the error inside every unit | 03 §5 | Robust |
| 6 | Best held-out model (conditions + phase + diagnostics): residual σ **16.9 mm** vs 22.0 mm raw, calibrated (90 % coverage 0.90), +0.33 nats/sample over a global model | 06 §1–2 | Six batches, one distance: says nothing yet about other geometries |
| 7 | A role swap starts a thermal transient: crystal offset moves ≈ 0.3 ppm over 10–15 s, bias drifts several mm/min and σ is higher in the first seconds of a segment | 02 §6, 03 §2 | Robust; exclude 15 s after every run start that follows a swap |
| 8 | Direction asymmetry: reverse − forward = −2.4 mm (−1.4 mm phase-corrected) → antenna-delay mismatch between the boards | 04 | Credible within session |
| 9 | Jitter "effect" on bias (+3.2 mm) is **confounded**: received power moved 0.22 dB between the 09:40 and 10:30 sessions, so the setup or temperature changed | 04 §4 | Not attributable to jitter |
| 10 | Back-to-back replicates agree to ≤ 0.6 mm bias and ≤ 1.7 % σ (between-batch SD 0.2 mm) | 04 §1, 07 §1 | **Lower bound**: re-mounting / another day not measured yet |
| 11 | The responder's POLL and FINAL receptions weigh ≈ 35 % and 15 % of the range, the logged ANSWER reception 50 %. The responder's first-path data is not logged, so up to half of the timestamp error is invisible to every diagnostic | 03 §1 | Arithmetic from the DS-TWR formula |

## Open questions → experiments

| Exp | Question | Design (each batch: settings of the experiment form) | Batches · time | Analyse in |
| --- | --- | --- | --- | --- |
| **E1** remount floor | How different is a *re-mounted* or *next-day* repeat? (the real A/A floor every claim is held to) | 1.0 m reference, 6 batches: boards removed and re-placed before each, 3 one day + 3 another; 6 runs × 75 s, `swaps_per_run=0` | 6 · 0.8 h | 04 §1, 07 §1 |
| **E2** warm-up / long run | Warm-up curve of bias and clock; Allan deviation to 10³ s | Cold boards, start recording immediately: 1 run × 40 min, no swap; twice (two days) | 2 · 1.4 h | 02 §5–6, 03 §2 |
| **E3** swap transient | Profile of the post-swap transient; does the phase curve shrink with swaps because of it? | 5 runs × 240 s, `swaps_per_run=3` (60 s segments); twice | 2 · 0.7 h | 02 §6, 03 §2–3 |
| **E4** distance | bias(d) (scale + offset), σ(d) law, path-loss exponent, phase curve vs d | 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 4, 5 m × 3 blocks, 1 m reference opening each block; 6 runs × 75 s | 27 · 3.8 h | 05 (`SWEEP="distance_m"`), 04, 06 (`NUM=["distance_m"]`) |
| **E5** sub-tap fine sweep | Does the phase curve depend on the time of flight modulo a CIR tap (period ≈ 15 cm)? mm-level linearity of the rig | 0.90 → 1.20 m in 2 cm steps × 2 blocks; 3 runs × 75 s | 32 · 2.8 h | 05 §2 + §5 |
| **E6** TX power | σ vs received power (link budget); saturation bias at high power | 7 presets 0 … −18 dB × 3 blocks at 1 m | 21 · 2.6 h | 05 (`SWEEP="tx_power_db"`), 04 |
| **E7** preamble / data rate / channel | One parameter at a time vs the 512-symbol reference | preamble 64, 128, 256, 1024; 850 kbps; channel 5 (changes antenna delay: compare σ and shape, not bias) × 3 blocks | 21 · 2.6 h | 04, 05 (`SWEEP="preamble"`) |
| **E8** rate × jitter | Phase dynamics and tones without the time confounding of finding 9 | 10/20/40 Hz × jitter 0/3 ms, interleaved, × 3 blocks | 18 · 2.2 h | 03 §4, 02 §4, 04 |
| **E9** yaw | Antenna pattern: TX yaw and RX yaw separately (0–180°), re-mounted each batch | 9 orientations × 3 blocks at 1 m (repeat at 2 m if time) | 27 · 3.3 h | 04, 05 (`SWEEP="tx_yaw_deg"`) |
| **E10** NLOS | Bias/σ/shape per material and position; which diagnostic detects it | wood, plastic, metal, human body, cardboard × mid / near RX, LOS reference opening each block | 22 · 2.7 h | 04 (`REFERENCES={"obstacle": "none"}`), 03 §5 |
| **E11** new room | Sealed test: do models trained on the lab generalise? | 0.5, 1, 2, 4 m in another room / day × 2 blocks. **Never used to choose a model**; score only | 8 · 1.1 h | 06 |

≈ 24 h of recording in total. Suggested order: **E2 first thing on a cold morning**, then E1 (spread over two days)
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

## Telemetry improvements that would raise the ceiling (not implemented)

These change the range record, so each needs firmware + `parse_range_line` + `REFERENCE.md` + fixtures in one
change and a `v` bump (see the CLAUDE.md rule).

1. **Responder first-path data.** Carry the responder's `ipatov_fp_index` (and first-path / RX power) of the POLL
   and FINAL receptions in the REPORT frame and emit them in the record. They weigh half of the range (finding 11),
   so the phase correction of notebook 03 could then cover all three receptions.
2. **Die temperature** of both DW3000s (`dwt_readtempvbat`), once per record or per second: separates thermal drift
   (findings 3, 7) from everything else.
3. Boot ID and firmware build ID (already a known gap).
4. Optional: an occasional CIR window around the first path (e.g. 1 record in 100) for NLOS work (E10).

## How the notebooks use new data

`00` inventory and labels → `01` look at a batch → `02` noise anatomy → `03` mechanisms (phase curve, diagnostics)
→ `04` matched contrasts for categorical factors / `05` response laws for swept factors → `06` rescore the
models (set `SAVE_SCOREBOARD = True` to keep the history) → `07` update the plan with the measured variance.
Every notebook selects data with `SINCE / RIG / NAME_CONTAINS` and picks up new factors automatically through
`data.varying_factors`.
