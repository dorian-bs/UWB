# Noise-characterisation notebooks

Run them in order after a recording session (or `make notebooks` from the repo root to re-run everything).
Each notebook starts with a **parameters** cell (selection `SINCE / RIG / NAME_CONTAINS`, settings in CAPITALS);
the code lives in [`uwbnoise/`](uwbnoise/__init__.py), so a notebook is parameters, plots and a few lines of glue.

| Notebook | Use it to |
| --- | --- |
| `00_data_inventory` | check what was recorded, labels, varying / confounded factors, run health |
| `01_session_explorer` | look at one batch or run in detail |
| `02_noise_anatomy` | describe the noise per condition: shape, dependence, spectra, Allan deviation, drift, variance split |
| `03_error_mechanisms` | explain it: DS-TWR timing, crystal offset, first-path phase curve, diagnostics, outliers |
| `03a_first_path_phase` | the first-path error of the three receptions in depth (v3 records): the logged phases, the phase bias read from the phase histogram (pixel locking) and its locks, the leading-edge shape model that removes most of the error, per-configuration comparison, live recipe |
| `04_condition_effects` | prove (or not) that a factor changes bias / σ / shape, against the A/A floor |
| `05_response_curves` | fit the law along a swept factor (distance, TX power, preamble, yaw …) |
| `06_noise_models` | rank models on held-out batches, simulate, export a model |
| `07_campaign_planning` | size the next experiments and print their randomised schedules |

**Labels.** Type `key=value` tags in the batch notes when recording (`d=1.5 tx_yaw=90 obstacle=wood mount=3`);
notebook 00 also appends every new batch to [`conditions.csv`](conditions.csv), where a label can be corrected or a
batch excluded (`include=False`). The CSV is never overwritten.

**Error columns.** `err_m = raw_m − distance_m` (recorded data, never modified), `err_full_m` (same from the
unrounded DS-TWR intervals), `err_pc_m` (first-path-phase-corrected, cross-fitted by batch, added by
`models.add_phase_corrected`). Notebook 03a adds `err_eq_m` (phase-histogram corrected, three receptions, no ground truth in the table, added by
`phase.add_equalised`) and `err_edge_m` (leading-edge shape model of the three receptions, cross-fitted by batch, added by
`phase.add_edge_corrected`).

**Power columns.** The loader derives them from the raw CIA fields of every record (`physics.receive_levels`); the
values stored in recordings made before record v4 are wrong and never read. `fp_gap_db` (RX minus first-path level) exists
for every record. `rx_level_db` / `fp_level_db` are the levels *before* the receiver's gain step: defined for every
record, but comparable only at the same gain step (inside one condition), so notebooks 01, 03, 03a and 06 use them as
diagnostics. `rx_power_dbm` / `fp_power_dbm` are the real levels (`+ 6 dB × ipatov_dgc`), NaN until the recording
carries the gain step (record v4); notebook 05 §4's path-loss exponent needs them.

The plan for the next recordings and the findings so far: [../docs/NOISE_CAMPAIGN.md](../docs/NOISE_CAMPAIGN.md).
