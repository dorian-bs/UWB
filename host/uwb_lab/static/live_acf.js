// Live autocorrelation: the ACF of the most recent samples, recomputed in the browser as data arrive.
// Like the host analysis it pairs samples exactly `lag` sequence numbers apart, so lost exchanges never
// bias it. Dense short lags test whiteness; geometric long lags show slow oscillations (negative lobes).
const ACF_LIVE_DEFAULTS = {enabled: false, signal: "residual_m", history: 1000, maxLag: 500, highpass: 0, height: 260};
const ACF_LIVE_STORAGE_KEY = "uwb-lab-live-acf-v1";
const ACF_LIVE_LAGS = [...Array.from({length: 20}, (_, index) => index + 1)];
for (let step = 1; step < 60; step++) {
  const lag = Math.round(20 * 1.12 ** step);
  if (lag > ACF_LIVE_LAGS.at(-1)) ACF_LIVE_LAGS.push(lag);
}

function acfSignals() {
  return typeof SPECTROGRAM_SIGNALS !== "undefined" ? SPECTROGRAM_SIGNALS : require("./spectrogram.js").SPECTROGRAM_SIGNALS;
}

function validateAcfSettings(value) {
  const settings = {...ACF_LIVE_DEFAULTS, ...value};
  const integer = (name, min, max) => {
    if (!Number.isInteger(settings[name]) || settings[name] < min || settings[name] > max) {
      throw new Error(`Autocorrelation: ${name === "maxLag" ? "maximum lag" : name} must be a whole number from ${min} to ${max}.`);
    }
  };
  if (typeof settings.enabled !== "boolean") throw new Error("Autocorrelation: invalid settings.");
  if (!acfSignals().some(([key]) => key === settings.signal)) throw new Error("Autocorrelation: unknown signal.");
  integer("history", 64, 2000);
  integer("maxLag", 5, 2000);
  integer("highpass", 0, 1000);
  integer("height", 160, 600);
  return Object.fromEntries(Object.keys(ACF_LIVE_DEFAULTS).map((key) => [key, settings[key]]));
}

// Subtract a centred running mean (edges use the samples available) to remove slow wander.
function acfHighPass(values, window) {
  if (window < 2 || values.length < 2) return values;
  const prefix = new Float64Array(values.length + 1);
  values.forEach((value, index) => { prefix[index + 1] = prefix[index] + value; });
  const half = Math.floor(window / 2);
  return values.map((value, index) => {
    const from = Math.max(0, index - half), to = Math.min(values.length, index + half + 1);
    return value - (prefix[to] - prefix[from]) / (to - from);
  });
}

// Distances are compared with the expected distance, so only the error is correlated.
const ACF_DISTANCE_SIGNALS = ["raw_m", "corrected_m"];

// The bias is removed per stretch: a direction swap, a new prior or a new expected distance (the setup moved)
// starts a new stretch, and so does a sequence reset. Each stretch is centred on its own mean and only samples
// inside one stretch are paired, so a step in the bias never shows up as correlation.
// Returns null until there are enough samples.
function computeLiveAcf(samples, settings) {
  const {signal, history, maxLag, highpass} = settings;
  const stretches = [];
  let current = null, previous = null;
  for (const sample of samples.slice(-history)) {
    const offset = ACF_DISTANCE_SIGNALS.includes(signal) ? sample.expected_m : 0;
    const value = sample[signal] - offset;
    if (!Number.isFinite(value) || !Number.isFinite(sample.seq)) continue;
    const key = [sample.board, sample.direction, sample.prior_revision, sample.expected_m].join("|");
    if (!current || key !== current.key || sample.seq <= previous) {
      current = {key, seq: [], values: []};
      stretches.push(current);
    }
    current.seq.push(sample.seq); current.values.push(value);
    previous = sample.seq;
  }
  const usable = stretches.filter((stretch) => stretch.values.length >= 20);
  const count = usable.reduce((sum, stretch) => sum + stretch.values.length, 0);
  if (count < 40) return null;
  const prepared = usable.map((stretch) => {
    const values = acfHighPass(Float64Array.from(stretch.values), highpass);
    const mean = values.reduce((sum, value) => sum + value, 0) / values.length;
    return {seq: stretch.seq, centered: values.map((value) => value - mean),
      position: new Map(stretch.seq.map((seq, index) => [seq, index]))};
  });
  const variance = prepared.reduce((sum, stretch) => sum + stretch.centered.reduce((acc, value) => acc + value * value, 0), 0) / count;
  if (!(variance > 0)) return null;
  const longest = Math.max(...usable.map((stretch) => stretch.values.length));
  const lags = [], rho = [];
  for (const lag of ACF_LIVE_LAGS) {
    if (lag > Math.min(maxLag, Math.floor(longest / 4))) break;
    let sum = 0, pairs = 0;
    for (const stretch of prepared) {
      stretch.seq.forEach((seq, index) => {
        const other = stretch.position.get(seq + lag);
        if (other !== undefined) { sum += stretch.centered[index] * stretch.centered[other]; pairs++; }
      });
    }
    if (pairs >= 10) { lags.push(lag); rho.push(sum / pairs / variance); }
  }
  if (!lags.length) return null;
  const firstNegative = rho.findIndex((value) => value < 0);
  return {lags, rho, limit: 1.96 / Math.sqrt(count), count, stretches: usable.length,
    firstNegative: firstNegative < 0 ? null : lags[firstNegative]};
}

function formatAcfSummary(model) {
  const parts = [`${model.count} samples${model.stretches > 1 ? ` in ${model.stretches} stretches` : ""}`, `lag 1 ${model.rho[0] >= 0 ? "+" : ""}${model.rho[0].toFixed(3)}`,
    `95% limit ±${model.limit.toFixed(3)}`];
  const outside = model.rho.filter((value) => Math.abs(value) > model.limit).length;
  parts.push(`${outside} of ${model.rho.length} lags outside`);
  parts.push(model.firstNegative === null ? "no negative lobe yet" : `first negative at lag ${model.firstNegative}`);
  return parts.join(" · ");
}

function drawLiveAcf(canvas, samples, settings, theme, hover = null, reuse = false) {
  const box = canvas.getBoundingClientRect(), scale = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.floor(box.width * scale)); canvas.height = Math.max(1, Math.floor(box.height * scale));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  const width = box.width, height = box.height;
  ctx.fillStyle = theme.panel; ctx.fillRect(0, 0, width, height);
  ctx.font = "11px ui-monospace, monospace";
  // A hover-only redraw reuses the last computed model so the plot cannot change under the cursor.
  const cached = reuse && canvas._acf && canvas._acf.settings === settings ? canvas._acf : null;
  const model = cached ? cached.model : computeLiveAcf(samples, settings);
  if (!model) {
    ctx.fillStyle = theme.text; ctx.textAlign = "center";
    ctx.fillText(`Collecting data: needs 40 samples with one expected distance, direction and prior of ${settings.signal}`, width / 2, height / 2);
    canvas._acf = null;
    return null;
  }
  const area = {left: 78, right: width - 24, top: 16, bottom: height - 46};
  const lo = Math.log(model.lags[0]), hi = Math.log(Math.max(model.lags.at(-1), model.lags[0] + 1));
  const px = (lag) => area.left + (Math.log(lag) - lo) / (hi - lo) * (area.right - area.left);
  const peak = Math.max(model.limit * 1.5, ...model.rho.map(Math.abs));
  const bound = Math.min(1, Math.ceil(peak * 20) / 20);
  const py = (value) => (area.top + area.bottom) / 2 - value / bound * (area.bottom - area.top) / 2;
  ctx.strokeStyle = theme.grid; ctx.lineWidth = 1; ctx.fillStyle = theme.text;
  for (const tick of [-1, -0.5, 0, 0.5, 1]) {
    const y = py(tick * bound);
    ctx.strokeStyle = tick === 0 ? theme.zero : theme.grid;
    ctx.beginPath(); ctx.moveTo(area.left, y); ctx.lineTo(area.right, y); ctx.stroke();
    ctx.textAlign = "right"; ctx.fillText((tick * bound).toFixed(2), area.left - 10, y + 4);
  }
  const marks = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000].filter((lag) => lag >= model.lags[0] && lag <= model.lags.at(-1));
  for (const lag of marks) {
    ctx.strokeStyle = theme.axis; ctx.beginPath(); ctx.moveTo(px(lag), area.bottom); ctx.lineTo(px(lag), area.bottom + 4); ctx.stroke();
    ctx.textAlign = "center"; ctx.fillText(String(lag), px(lag), area.bottom + 19);
  }
  ctx.save();
  ctx.setLineDash([5, 4]); ctx.strokeStyle = theme.zero; ctx.lineWidth = 1;
  for (const sign of [1, -1]) {
    ctx.beginPath(); ctx.moveTo(area.left, py(sign * model.limit)); ctx.lineTo(area.right, py(sign * model.limit)); ctx.stroke();
  }
  ctx.restore();
  const color = theme.curves[0];
  ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 1.5;
  ctx.beginPath();
  model.lags.forEach((lag, index) => { if (index) ctx.lineTo(px(lag), py(model.rho[index])); else ctx.moveTo(px(lag), py(model.rho[index])); });
  ctx.stroke();
  model.lags.forEach((lag, index) => {
    const outside = Math.abs(model.rho[index]) > model.limit;
    ctx.globalAlpha = outside ? 1 : 0.55;
    ctx.beginPath(); ctx.arc(px(lag), py(model.rho[index]), outside ? 3 : 2, 0, 2 * Math.PI); ctx.fill();
  });
  ctx.globalAlpha = 1;
  ctx.strokeStyle = theme.axis; ctx.strokeRect(area.left, area.top, area.right - area.left, area.bottom - area.top);
  ctx.fillStyle = theme.text;
  ctx.save();
  ctx.translate(14, (area.top + area.bottom) / 2); ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center"; ctx.fillText("Autocorrelation", 0, 0);
  ctx.restore();
  ctx.textAlign = "center"; ctx.fillText("Lag (samples, log scale)", (area.left + area.right) / 2, height - 8);
  canvas._acf = {settings, model, area};
  if (hover && hover.x >= area.left && hover.x <= area.right && hover.y >= area.top && hover.y <= area.bottom) {
    let nearest = 0;
    model.lags.forEach((lag, index) => { if (Math.abs(px(lag) - hover.x) < Math.abs(px(model.lags[nearest]) - hover.x)) nearest = index; });
    const value = model.rho[nearest];
    const label = `lag ${model.lags[nearest]}  ${value >= 0 ? "+" : ""}${value.toFixed(3)}  (${Math.abs(value) > model.limit ? "outside" : "within"} noise)`;
    ctx.strokeStyle = theme.text; ctx.beginPath(); ctx.arc(px(model.lags[nearest]), py(value), 5, 0, 2 * Math.PI); ctx.stroke();
    const textWidth = ctx.measureText(label).width + 10;
    const x = Math.min(Math.max(hover.x + 10, area.left), area.right - textWidth);
    ctx.fillStyle = "rgba(10,14,13,.88)"; ctx.fillRect(x, area.top + 4, textWidth, 18);
    ctx.fillStyle = "#e8efec"; ctx.textAlign = "left"; ctx.fillText(label, x + 5, area.top + 16);
  }
  return {model};
}

if (typeof module !== "undefined") module.exports = {
  ACF_LIVE_DEFAULTS, ACF_LIVE_STORAGE_KEY, ACF_LIVE_LAGS, validateAcfSettings, acfHighPass, computeLiveAcf, formatAcfSummary, drawLiveAcf,
};
