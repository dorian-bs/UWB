function experimentPayload(fields) {
  const numeric = (name, integer, minimum, inclusive = true) => {
    const raw = fields[name];
    const value = Number(raw);
    if (raw === "" || raw == null || !Number.isFinite(value) ||
        (integer && !Number.isInteger(value)) || (inclusive ? value < minimum : value <= minimum)) {
      throw new Error(`Invalid ${name.replaceAll("_", " ")}`);
    }
    return value;
  };
  return {
    name: String(fields.name || "experiment"), notes: String(fields.notes || ""),
    duration_s: numeric("duration_s", false, 0, false),
    run_count: numeric("run_count", true, 1),
    interval_s: numeric("interval_s", false, 0),
    start_delay_s: numeric("start_delay_s", false, 0),
    manual_start: fields.manual_start === true || fields.manual_start === "on",
    swaps_per_run: fields.swaps_per_run === undefined ? -1 : numeric("swaps_per_run", true, -1),
  };
}

// Swaps split a run into swaps + 1 equal segments; an odd swap count gives each direction the same number of them.
function swapSpacing(durationS, swaps) {
  if (!Number.isInteger(swaps) || swaps < -1) return { error: "Enter a whole number of swaps: -1, 0 or an odd number." };
  if (swaps === -1) return { off: true };
  if (swaps === 0) return { message: "Direction alternates between runs." };
  if (swaps % 2 === 0) return { error: `Use -1, 0 or an odd number of swaps (try ${swaps + 1}) so both directions get equal measurement time.` };
  if (!(durationS > 0)) return { error: "Enter a run length first." };
  const spacing = durationS / (swaps + 1);
  if (spacing < 5) return { error: `Only ${spacing.toFixed(1)} s between swaps; at least 5 s is needed.` };
  return { spacing, perDirection: durationS / 2 };
}

function experimentTotalRemaining(state) {
  const run = state.duration_s + state.start_delay_s;
  const left = state.run_count - state.run_index;
  const current = state.remaining_s;
  if (state.phase === "recording") return current + left * run + left * state.interval_s;
  if (state.phase === "interval") return current + left * run + Math.max(0, left - 1) * state.interval_s;
  if (state.phase === "delay") return current + state.duration_s + left * (run + state.interval_s);
  return run + left * (run + state.interval_s);
}

function formatDuration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(total / 60);
  return minutes ? `${minutes} min ${total % 60} s` : `${total} s`;
}

function formatProgress(elapsed, total) {
  const done = Math.min(Math.round(elapsed), Math.round(total));
  return Math.round(total) < 60 ? `${done} / ${formatDuration(total)}` : `${formatDuration(done)} / ${formatDuration(total)}`;
}

function experimentLocked(experiment) {
  return experiment?.active === true;
}

function startExperimentPanel({ request, showError, refreshStatus }) {
  const byId = (id) => document.getElementById(id);
  let submitting = false;
  const form = byId("experiment-form");
  function showSwapSpacing() {
    const note = byId("swap-spacing");
    const result = swapSpacing(Number(form.elements.duration_s.value), Number(form.elements.swaps_per_run.value));
    note.hidden = Boolean(result.off);
    note.textContent = result.error || result.message || (result.off ? "" : `Swap every ${result.spacing.toFixed(1)} s`);
    note.classList.toggle("error", Boolean(result.error));
  }
  form.addEventListener("input", showSwapSpacing);
  showSwapSpacing();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("experiment-error", "");
    submitting = true;
    byId("experiment-start").disabled = true;
    try {
      const payload = experimentPayload(Object.fromEntries(new FormData(event.target)));
      await request("/api/experiments/start", {method: "POST", body: JSON.stringify(payload)});
    } catch (error) { showError("experiment-error", error.message); }
    finally { submitting = false; await refreshStatus(); }
  });
  byId("experiment-next").addEventListener("click", async () => {
    byId("experiment-next").disabled = true;
    try { await request("/api/experiments/next", {method: "POST"}); }
    catch (error) { showError("experiment-error", error.message); }
    finally { await refreshStatus(); }
  });
  byId("experiment-stop").addEventListener("click", async () => {
    byId("experiment-stop").disabled = true;
    try { await request("/api/experiments/stop", {method: "POST"}); }
    catch (error) { showError("experiment-error", error.message); }
    finally { await refreshStatus(); }
  });
  return {
    update(status) {
      const state = status.experiment;
      const locked = experimentLocked(state);
      const sweeping = status.sweep?.active === true;
      const busy = locked || sweeping;
      const calibrating = status.calibration?.active === true;
      byId("experiment-fields").disabled = busy || submitting || calibrating;
      byId("experiment-start").disabled = busy || submitting || status.recording ||
        !status.connected || !status.prior || status.radio?.busy === true || calibrating;
      byId("experiment-stop").disabled = !busy;
      byId("experiment-stop").textContent = sweeping ? "Stop sweep" : "Stop batch";
      const waiting = locked && state.phase === "waiting";
      byId("experiment-next").hidden = !waiting;
      byId("experiment-next").disabled = !waiting;
      if (waiting) byId("experiment-next").textContent = `Start run ${state.run_index}/${state.run_count}`;
      for (const form of ["prior-form", "recording-form"]) {
        byId(form).querySelectorAll("input,select,button").forEach((input) => { input.disabled = busy || calibrating; });
      }
      const prior = locked ? state.prior : status.prior;
      byId("experiment-prior").textContent = prior
        ? `${prior.mode} prior: ${formatAnalysisValue(prior.expected_distance_m, "m")} m, uncertainty ${formatAnalysisValue(prior.uncertainty_m, "m")} m; revision ${prior.revision}.`
        : "Set a distance or position prior above.";
      byId("experiment-state").textContent = state.batch_id
        ? `${locked ? state.phase : state.outcome} - run ${state.run_index}/${state.run_count}`
        : "No batch started";
      if (locked && state.phase === "waiting") {
        byId("experiment-timing").textContent =
          `Run ${state.run_index}/${state.run_count} waiting · ${formatDuration(experimentTotalRemaining(state))} total`;
      } else if (locked && state.phase === "delay") {
        byId("experiment-timing").textContent =
          `Run ${state.run_index} starts in ${formatDuration(state.remaining_s)} · ${formatDuration(experimentTotalRemaining(state))} left`;
      } else if (locked) {
        byId("experiment-timing").textContent =
          `${formatProgress(state.elapsed_s, state.elapsed_s + state.remaining_s)} · ${formatDuration(experimentTotalRemaining(state))} left`;
      } else if (state.batch_id) {
        byId("experiment-timing").textContent = `Batch ${state.batch_id}: ${state.outcome}`;
      }
      const progress = byId("experiment-progress");
      progress.max = state.run_count || 1;
      const fraction = state.elapsed_s / (state.elapsed_s + state.remaining_s || 1);
      progress.value = state.outcome === "completed" ? state.run_count :
        state.phase === "interval" ? state.run_index :
          state.phase === "waiting" || state.phase === "delay" ? state.run_index - 1 :
          Math.max(0, state.run_index - 1 + (locked ? fraction : 0));
      if (state.error) showError("experiment-error", state.error);
    },
  };
}

// ---- Exploratory sweep: every combination of the ticked radio settings runs as one batch ----
const SWEEP_FACTORS = [
  {key: "channel", title: "Channel", options: [[5, "5"], [9, "9"]]},
  {key: "preamble", title: "Preamble (symbols)", options: [64, 128, 256, 512, 1024].map((value) => [value, String(value)])},
  {key: "data_rate", title: "Data rate", options: [[850, "850 kbps"], [6800, "6.8 Mbps"]]},
  {key: "tx_power", title: "TX power", options: [
    [0xFEFEFEFE, "max"], [0x9E9E9E9E, "-3 dB"], [0x85858585, "-6 dB"], [0x4A4A4A4A, "-9 dB"],
    [0x3D3D3D3D, "-12 dB"], [0x48484848, "-15 dB"], [0x30303030, "-18 dB"]]},
  {key: "sampling_hz", title: "Ranging rate", options: [1, 2, 5, 10, 20, 50].map((value) => [value, `${value} Hz`])},
];
const SWEEP_LIMIT = 200;
const SWEEP_RADIO_SECONDS = 4; // pausing, reconfiguring and resuming both boards between combinations

function sweepCount(selected) {
  return SWEEP_FACTORS.reduce((count, factor) => count * (selected[factor.key]?.length || 0), 1);
}

// Seconds one combination takes: its batch (without direction-swap pauses) plus the radio change before it.
function sweepBatchSeconds(batch) {
  return batch.run_count * (batch.duration_s + batch.start_delay_s) + (batch.run_count - 1) * batch.interval_s;
}

function formatSweepDuration(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return seconds < 60 ? `${Math.round(seconds)} s` : `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")} min`;
}

// What the sweep form would start, or the reason it cannot: { count, seconds, error }.
function sweepSummary(batch, selected) {
  const empty = SWEEP_FACTORS.filter((factor) => !selected[factor.key]?.length).map((factor) => factor.title);
  if (empty.length) return {error: `Tick at least one value for: ${empty.join(", ")}.`};
  const count = sweepCount(selected);
  if (count > SWEEP_LIMIT) return {error: `${count} combinations is too many; the limit is ${SWEEP_LIMIT}.`};
  if (batch.manual_start) return {error: "Untick \"Start each run manually\": a sweep runs without anyone present."};
  return {count, seconds: count * (sweepBatchSeconds(batch) + SWEEP_RADIO_SECONDS)};
}

function sweepPayload(batch, selected, jitterMs, shuffle) {
  const jitter = Number(jitterMs);
  if (!Number.isInteger(jitter) || jitter < 0) throw new Error("Invalid jitter");
  const summary = sweepSummary(batch, selected);
  if (summary.error) throw new Error(summary.error);
  return {batch, ...Object.fromEntries(SWEEP_FACTORS.map((factor) => [factor.key, selected[factor.key]])),
    jitter_ms: jitter, shuffle: shuffle === true};
}

// One row per planned combination: how far the sweep has got with it.
function sweepRows(sweep) {
  return (sweep.labels || []).map((label, index) => {
    const result = sweep.results?.[index];
    if (result) {
      const state = result.outcome === "completed" ? "done" : result.outcome === "failed" ? "failed" : "stopped";
      return {label, state, note: result.error || ""};
    }
    if (sweep.active && index === (sweep.results?.length || 0)) {
      return {label, state: "running", note: sweep.step === "radio" ? "setting radio" : "recording"};
    }
    return {label, state: "pending", note: ""};
  });
}

function sweepTimeLeft(sweep, experiment) {
  const done = sweep.results?.length || 0;
  const perCombination = sweepBatchSeconds(experiment) + SWEEP_RADIO_SECONDS;
  const current = experiment.active ? experimentTotalRemaining(experiment) : perCombination;
  return current + Math.max(0, sweep.total - done - 1) * perCombination;
}

// Combination chips pre-ticked to the boards' current settings (or common defaults without hardware).
function sweepDefaults(state) {
  const current = state
    ? {channel: state.channel, preamble: state.preamble, data_rate: state.data_rate, tx_power: state.tx_power,
      sampling_hz: 1000 / state.period_ms}
    : {channel: 5, preamble: 128, data_rate: 850, tx_power: 0xFEFEFEFE, sampling_hz: 10};
  return Object.fromEntries(SWEEP_FACTORS.map((factor) => {
    const distance = ([value]) => Math.abs(value - current[factor.key]);
    // Rates snap to the nearest preset; the other settings must match exactly or nothing is ticked.
    const match = factor.key === "sampling_hz"
      ? factor.options.reduce((best, option) => (distance(option) < distance(best) ? option : best))
      : factor.options.find((option) => distance(option) === 0);
    return [factor.key, match ? [match[0]] : []];
  }));
}

function startSweepPanel({ request, showError, refreshStatus }) {
  const byId = (id) => document.getElementById(id);
  const form = byId("sweep-form");
  let submitting = false;
  let seeded = false;
  let latest = null;
  byId("sweep-factors").innerHTML = SWEEP_FACTORS.map((factor) => `
    <div class="sweep-factor" role="group" aria-label="${factor.title}">
      <div class="sweep-factor-head"><span>${factor.title}</span><button type="button" class="sweep-all" data-factor="${factor.key}">all</button></div>
      <div class="chips">${factor.options.map(([value, text]) =>
        `<label class="chip"><input type="checkbox" name="${factor.key}_${value}" data-factor="${factor.key}" value="${value}"><span>${text}</span></label>`).join("")}</div>
    </div>`).join("");
  const chips = (factor) => [...form.querySelectorAll(`input[data-factor="${factor}"]`)];
  const selection = () => Object.fromEntries(SWEEP_FACTORS.map((factor) =>
    [factor.key, chips(factor.key).filter((chip) => chip.checked).map((chip) => Number(chip.value))]));
  const batchFields = () => experimentPayload(Object.fromEntries(new FormData(byId("experiment-form"))));

  function tick(values) {
    for (const factor of SWEEP_FACTORS) chips(factor.key).forEach((chip) => { chip.checked = values[factor.key].includes(Number(chip.value)); });
  }
  function showPlan() {
    for (const button of form.querySelectorAll(".sweep-all")) {
      button.textContent = chips(button.dataset.factor).every((chip) => chip.checked) ? "none" : "all";
    }
    let text = "", error = false;
    try {
      const picked = selection();
      const summary = sweepSummary(batchFields(), picked);
      const sizes = SWEEP_FACTORS.map((factor) => picked[factor.key].length).filter((size) => size > 0);
      if (summary.error) { text = summary.error; error = true; } else if (!latest?.connected) {
        text = "Waiting for a connected source."; error = true;
      } else if (!latest?.prior) {
        text = "Set a geometry prior above first."; error = true;
      } else {
        text = `${sizes.join(" × ")} = ${summary.count} ${summary.count === 1 ? "combination" : "combinations"} · ` +
          `about ${formatSweepDuration(summary.seconds)} in total`;
      }
      byId("sweep-start").textContent = summary.count ? `Start sweep (${summary.count})` : "Start sweep";
      byId("sweep-badge").textContent = summary.count ? String(summary.count) : "";
      byId("sweep-badge").hidden = !summary.count;
      byId("sweep-start").dataset.ready = String(!summary.error && Boolean(latest?.connected && latest?.prior));
    } catch (problem) {
      text = `Check the Batch settings above: ${problem.message}`; error = true;
      byId("sweep-start").dataset.ready = "false";
    }
    const note = byId("sweep-summary");
    note.textContent = text;
    note.classList.toggle("warn", error);
  }
  form.addEventListener("input", showPlan);
  byId("experiment-form").addEventListener("input", showPlan);
  form.addEventListener("click", (event) => {
    const button = event.target.closest?.(".sweep-all");
    if (!button) return;
    const all = !chips(button.dataset.factor).every((chip) => chip.checked);
    chips(button.dataset.factor).forEach((chip) => { chip.checked = all; });
    form.dispatchEvent(new Event("input", {bubbles: true}));
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("sweep-error", "");
    submitting = true;
    byId("sweep-start").disabled = true;
    try {
      const payload = sweepPayload(batchFields(), selection(), form.elements.jitter_ms.value, form.elements.shuffle.checked);
      await request("/api/experiments/sweep", {method: "POST", body: JSON.stringify(payload)});
    } catch (error) { showError("sweep-error", error.message); }
    finally { submitting = false; await refreshStatus(); }
  });

  function renderProgress(status) {
    const sweep = status.sweep, experiment = status.experiment;
    const show = Boolean(sweep.sweep_id) && sweep.total > 0;
    byId("sweep-progress").hidden = !show;
    const rows = show ? sweepRows(sweep) : [];
    byId("sweep-order-panel").hidden = !show;
    byId("sweep-order").replaceChildren(...rows.map((row, index) => {
      const item = document.createElement("li");
      item.dataset.state = row.state;
      item.textContent = `${index + 1}. ${row.label}${row.note ? ` — ${row.note}` : ""}`;
      if (row.state === "failed" && row.note) item.title = row.note;
      return item;
    }));
    if (!show) return;
    const done = sweep.results.length;
    const current = sweep.active ? Math.min(done + 1, sweep.total) : done;
    byId("sweep-progress-bar").max = sweep.total;
    byId("sweep-progress-bar").value = done + (sweep.active && experiment.active ? (experiment.run_index - 1) / experiment.run_count : 0);
    byId("sweep-progress-title").textContent = `Sweep: ${sweep.name}`;
    const failed = rows.filter((row) => row.state === "failed").length;
    byId("sweep-progress-state").textContent = sweep.active
      ? `combination ${current}/${sweep.total} · ${sweep.labels[current - 1]}`
      : `${sweep.outcome} · ${done}/${sweep.total} combinations${failed ? `, ${failed} failed` : ""}`;
    byId("sweep-progress-timing").textContent = sweep.active
      ? `${formatSweepDuration(sweepTimeLeft(sweep, experiment))} left · closing the browser does not stop the sweep`
      : sweep.error || "";
  }

  return {
    update(status) {
      latest = status;
      if (!seeded && (status.radio?.boards?.tx?.state || !status.radio?.supported)) {
        seeded = true;
        if (!chips("channel").some((chip) => chip.checked)) tick(sweepDefaults(status.radio?.boards?.tx?.state));
      }
      const busy = status.sweep?.active === true || status.experiment?.active === true;
      byId("sweep-fields").disabled = busy || submitting || status.calibration?.active === true;
      if (busy) {
        byId("sweep-summary").textContent = status.sweep?.active ? "Sweep running; progress is shown above." : "A batch is running.";
        byId("sweep-summary").classList.remove("warn");
        byId("sweep-start").dataset.ready = "false";
      } else showPlan();
      byId("sweep-start").disabled = busy || submitting || status.recording || status.radio?.busy === true ||
        status.calibration?.active === true || byId("sweep-start").dataset.ready !== "true";
      renderProgress(status);
      if (status.sweep?.error) showError("sweep-error", status.sweep.error);
    },
  };
}

if (typeof module !== "undefined") {
  module.exports = {
    experimentPayload, experimentLocked, swapSpacing, SWEEP_FACTORS, sweepCount, sweepSummary, sweepPayload,
    sweepRows, sweepTimeLeft, sweepDefaults, formatSweepDuration,
  };
}
