// Live spectrogram: sliding-window spectra of the most recent samples, computed in the browser.
// Windows are defined on device time (time_ms) and use a non-uniform DFT, so lost exchanges and
// jitter do not smear the spectrum; the frequency axis comes from the median sample period.
const SPECTROGRAM_SIGNALS = [
  ["residual_m", "Residual (m)"], ["raw_m", "Raw distance (m)"], ["corrected_m", "Corrected distance (m)"],
  ["rx_power_dbm", "RX power (dBm)"], ["fp_power_dbm", "First-path power (dBm)"], ["fp_gap_db", "RX - first-path gap (dB)"],
];
const SPECTROGRAM_SCALES = [
  ["median", "dB over median level"],
  ["bin", "dB over each frequency's median (whitened)"],
  ["absolute", "Absolute PSD (dB re 1 unit^2/Hz)"],
];
const SPECTROGRAM_DEFAULTS = {
  enabled: false, signal: "residual_m", segment: 64, hop: 8, history: 1000, scale: "median",
  auto: true, min: -10, max: 20, maxHz: 0, height: 300, peak: true,
};
const SPECTROGRAM_STORAGE_KEY = "uwb-lab-spectrogram-v1";
const SPECTROGRAM_MIN_SEGMENT = 16, SPECTROGRAM_MAX_COLUMNS = 400, SPECTROGRAM_MAX_FREQUENCIES = 96;

function validateSpectrogramSettings(value) {
  const settings = { ...SPECTROGRAM_DEFAULTS, ...value };
  const integer = (name, min, max) => {
    if (!Number.isInteger(settings[name]) || settings[name] < min || settings[name] > max) {
      throw new Error(`Spectrogram: ${name} must be a whole number from ${min} to ${max}.`);
    }
  };
  if (typeof settings.enabled !== "boolean" || typeof settings.auto !== "boolean" || typeof settings.peak !== "boolean") {
    throw new Error("Spectrogram: invalid settings.");
  }
  if (!SPECTROGRAM_SIGNALS.some(([key]) => key === settings.signal)) throw new Error("Spectrogram: unknown signal.");
  if (!SPECTROGRAM_SCALES.some(([key]) => key === settings.scale)) throw new Error("Spectrogram: unknown colour scale.");
  integer("segment", SPECTROGRAM_MIN_SEGMENT, 512);
  integer("hop", 1, 256);
  integer("history", 64, 2000);
  integer("height", 180, 600);
  if (settings.hop > settings.segment) throw new Error("Spectrogram: step cannot exceed the window length.");
  if (settings.history < 2 * settings.segment) throw new Error("Spectrogram: history must cover at least two windows.");
  if (!Number.isFinite(settings.maxHz) || settings.maxHz < 0) throw new Error("Spectrogram: top frequency must be 0 (Nyquist) or more.");
  if (!Number.isFinite(settings.min) || !Number.isFinite(settings.max) || settings.min >= settings.max) {
    throw new Error("Spectrogram: colour minimum must be below maximum.");
  }
  return Object.fromEntries(Object.keys(SPECTROGRAM_DEFAULTS).map((key) => [key, settings[key]]));
}

function percentile(sorted, fraction) {
  if (!sorted.length) return NaN;
  return sorted[Math.min(sorted.length - 1, Math.max(0, Math.round(fraction * (sorted.length - 1))))];
}

function median(values) {
  const sorted = Float64Array.from(values).sort();
  return percentile(sorted, 0.5);
}

// Returns null when there is not yet one full window. Columns are ordered oldest to newest.
function computeSpectrogram(samples, settings) {
  const { signal, segment, hop } = settings;
  let points = samples.filter((sample) => Number.isFinite(sample[signal]) && Number.isFinite(sample.time_ms));
  // A device restart resets time_ms; only the newest uninterrupted stretch is comparable.
  let start = 0;
  points.forEach((sample, index) => { if (index && sample.time_ms <= points[index - 1].time_ms) start = index; });
  points = points.slice(start);
  if (points.length < segment) return null;
  const deltas = points.slice(1).map((sample, index) => sample.time_ms - points[index].time_ms);
  // The period is snapped to a coarse (4 %) grid of whole milliseconds, so jitter or a few lost exchanges
  // do not move the frequency bins or the window grid from one update to the next.
  const measuredMs = median(deltas);
  const periodMs = Math.max(1, Math.round(1.04 ** Math.round(Math.log(measuredMs) / Math.log(1.04))));
  if (!(measuredMs > 0)) return null;
  const period = periodMs / 1000;
  const fs = 1 / period, width = segment * period, resolution = fs / segment, nyquist = fs / 2;
  const topHz = settings.maxHz > 0 ? Math.min(settings.maxHz, nyquist) : nyquist;
  const bins = Math.max(1, Math.min(Math.floor(topHz / resolution), segment / 2));
  const stride = Math.max(1, Math.ceil(bins / SPECTROGRAM_MAX_FREQUENCIES));
  const frequencies = [];
  for (let bin = 1; bin <= bins; bin += stride) frequencies.push(bin * resolution);
  const seconds = points.map((sample) => sample.time_ms / 1000);
  const last = seconds.at(-1);
  const columns = [], times = [];
  // Windows end on a fixed grid in device time, so a window keeps exactly the same samples (and the
  // same spectrum) as new data arrives; only the newest column is added, none is re-cut.
  const stepMs = hop * periodMs, step = stepMs / 1000;
  let skipped = 0;
  for (let endMs = Math.floor(points.at(-1).time_ms / stepMs) * stepMs; ; endMs -= stepMs) {
    const end = endMs / 1000;
    if (end - width < seconds[0] - 1e-9) break;
    if (columns.length >= SPECTROGRAM_MAX_COLUMNS) break;
    let low = 0, high = seconds.length;
    while (low < high) { const mid = (low + high) >> 1; if (seconds[mid] < end - width) low = mid + 1; else high = mid; }
    let top = low;
    while (top < seconds.length && seconds[top] <= end + 1e-9) top++;
    const count = top - low;
    if (count < 0.6 * segment) { skipped++; continue; }
    let mean = 0;
    for (let index = low; index < top; index++) mean += points[index][signal];
    mean /= count;
    const weights = new Float64Array(count), values = new Float64Array(count), offsets = new Float64Array(count);
    let energy = 0;
    for (let index = 0; index < count; index++) {
      offsets[index] = seconds[low + index] - (end - width);
      weights[index] = 0.5 * (1 - Math.cos(2 * Math.PI * offsets[index] / width));
      values[index] = (points[low + index][signal] - mean) * weights[index];
      energy += weights[index] * weights[index];
    }
    if (!(energy > 0)) { skipped++; continue; }
    const row = new Float64Array(frequencies.length);
    frequencies.forEach((frequency, slot) => {
      let re = 0, im = 0;
      const omega = 2 * Math.PI * frequency;
      for (let index = 0; index < count; index++) {
        const angle = omega * offsets[index];
        re += values[index] * Math.cos(angle); im -= values[index] * Math.sin(angle);
      }
      // One-sided PSD density; the segment/count factor compensates for lost exchanges in the window.
      row[slot] = 2 * (re * re + im * im) / (fs * energy) * (segment / count);
    });
    columns.push(row); times.push(end - last);
  }
  if (!columns.length) return null;
  columns.reverse(); times.reverse();
  const rowHz = frequencies.length > 1 ? frequencies[1] - frequencies[0] : resolution;
  return { times, frequencies, columns, fs, resolution, nyquist, period, skipped, width, signal, step, rowHz };
}

// Converts power to dB for the chosen scale and attaches the colour range and dominant-tone track.
function spectrogramImage(model, settings) {
  const { columns, frequencies } = model;
  const all = Float64Array.from(columns.flatMap((row) => Array.from(row)));
  const positive = all.filter((value) => value > 0);
  const floor = Math.max(1e-30, (positive.length ? Math.min(...positive) : 1) * 0.01);
  const level = median(positive.length ? positive : [1]);
  const binLevel = frequencies.map((_, slot) => {
    const column = columns.map((row) => row[slot]).filter((value) => value > 0);
    return column.length ? median(column) : level;
  });
  const db = columns.map((row) => Array.from(row, (value, slot) => {
    const reference = settings.scale === "bin" ? binLevel[slot] : settings.scale === "median" ? level : 1;
    return 10 * Math.log10(Math.max(value, floor) / reference);
  }));
  const sorted = Float64Array.from(db.flat()).sort();
  let min = settings.min, max = settings.max;
  if (settings.auto) {
    min = percentile(sorted, 0.01); max = Math.max(percentile(sorted, 0.997), min + 3);
  }
  // The dominant tone of each window. A new track needs a clear lift (6 dB over the window median);
  // an existing one is followed through the bins around it down to 3 dB so it does not flicker.
  let previous = -1;
  const peaks = db.map((row) => {
    const rowMedian = median(row);
    let best = 0;
    row.forEach((value, slot) => { if (value > row[best]) best = slot; });
    let slot = -1;
    if (previous >= 0) {
      let near = previous;
      for (let k = Math.max(0, previous - 2); k <= Math.min(row.length - 1, previous + 2); k++) {
        if (row[k] > row[near]) near = k;
      }
      if (row[near] - rowMedian >= 3 && row[near] >= row[best] - 3) slot = near;
    }
    if (slot < 0 && row[best] - rowMedian >= 6) slot = best;
    previous = slot;
    return slot < 0 ? null : { frequency: frequencies[slot], lift: row[slot] - rowMedian };
  });
  return { db, min, max, peaks };
}

function formatSpectrogramSummary(model, image) {
  const latest = image.peaks.at(-1);
  const parts = [
    `Fs ${model.fs.toFixed(1)} Hz`, `resolution ${model.resolution.toFixed(2)} Hz`,
    `window ${model.width.toFixed(1)} s`, `${model.columns.length} windows`,
  ];
  if (model.skipped) parts.push(`${model.skipped} skipped (too many lost samples)`);
  parts.push(latest ? `latest tone ${latest.frequency.toFixed(2)} Hz (+${latest.lift.toFixed(0)} dB)` : "no dominant tone");
  return parts.join(" · ");
}

function drawSpectrogram(canvas, samples, settings, theme, hover = null, reuse = false) {
  const box = canvas.getBoundingClientRect(), scale = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.floor(box.width * scale)); canvas.height = Math.max(1, Math.floor(box.height * scale));
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  const width = box.width, height = box.height;
  ctx.fillStyle = theme.panel; ctx.fillRect(0, 0, width, height);
  ctx.font = "11px ui-monospace, monospace";
  // A hover-only redraw reuses the last computed model so the bins cannot change under the cursor.
  const cached = reuse && canvas._spectrogram && canvas._spectrogram.settings === settings ? canvas._spectrogram : null;
  const model = cached ? cached.model : computeSpectrogram(samples, settings);
  if (!model) {
    ctx.fillStyle = theme.text; ctx.textAlign = "center";
    ctx.fillText(`Collecting data: needs ${settings.segment} samples of ${settings.signal}`, width / 2, height / 2);
    canvas._spectrogram = null;
    return null;
  }
  const image = cached ? cached.image : spectrogramImage(model, settings);
  const area = { left: 78, right: width - 84, top: 16, bottom: height - 46 };
  const span = image.max - image.min || 1;
  const t0 = model.times[0] - model.step, t1 = 0;
  const f0 = model.frequencies[0] - model.rowHz / 2, f1 = model.frequencies.at(-1) + model.rowHz / 2;
  const px = (t) => area.left + (t - t0) / (t1 - t0) * (area.right - area.left);
  const py = (f) => area.bottom - (f - f0) / (f1 - f0) * (area.bottom - area.top);
  const buffer = document.createElement("canvas");
  buffer.width = model.columns.length; buffer.height = model.frequencies.length;
  const bufferContext = buffer.getContext("2d"), pixels = bufferContext.createImageData(buffer.width, buffer.height);
  image.db.forEach((row, column) => row.forEach((value, slot) => {
    const offset = ((model.frequencies.length - 1 - slot) * buffer.width + column) * 4;
    pixels.data.set([...heatColor((value - image.min) / span), 255], offset);
  }));
  bufferContext.putImageData(pixels, 0, 0);
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(buffer, area.left, area.top, area.right - area.left, area.bottom - area.top);
  if (settings.peak) {
    ctx.strokeStyle = "rgba(255,255,255,.85)"; ctx.lineWidth = 1.5; ctx.setLineDash([]);
    ctx.beginPath();
    let drawing = false;
    image.peaks.forEach((peak, column) => {
      if (!peak) {
        // Bridge gaps of up to two windows so the track does not break on a weak window.
        const next = image.peaks.slice(column + 1, column + 3).some(Boolean);
        if (!next) drawing = false;
        return;
      }
      const x = area.left + (column + 0.5) / model.columns.length * (area.right - area.left), y = py(peak.frequency);
      if (drawing) ctx.lineTo(x, y); else { ctx.moveTo(x, y); drawing = true; }
    });
    ctx.stroke();
  }
  ctx.strokeStyle = theme.axis; ctx.lineWidth = 1; ctx.strokeRect(area.left, area.top, area.right - area.left, area.bottom - area.top);
  ctx.fillStyle = theme.text;
  for (let tick = 0; tick <= 4; tick++) {
    const frequency = f0 + (f1 - f0) * tick / 4, seconds = t0 + (t1 - t0) * tick / 4;
    ctx.strokeStyle = theme.axis; ctx.beginPath();
    ctx.moveTo(area.left - 4, py(frequency)); ctx.lineTo(area.left, py(frequency));
    ctx.moveTo(px(seconds), area.bottom); ctx.lineTo(px(seconds), area.bottom + 4); ctx.stroke();
    ctx.textAlign = "right"; ctx.fillText(frequency.toFixed(frequency < 10 ? 1 : 0), area.left - 10, py(frequency) + 4);
    ctx.textAlign = "center"; ctx.fillText(tick === 4 ? "now" : `${seconds.toFixed(0)} s`, px(seconds), area.bottom + 19);
  }
  ctx.save();
  ctx.translate(14, (area.top + area.bottom) / 2); ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center"; ctx.fillText("Frequency (Hz)", 0, 0);
  ctx.restore();
  ctx.textAlign = "center"; ctx.fillText("Time before newest sample", (area.left + area.right) / 2, height - 8);
  const barLeft = width - 66, barHeight = area.bottom - area.top;
  for (let step = 0; step < barHeight; step++) {
    ctx.fillStyle = `rgb(${heatColor(1 - step / barHeight).join(",")})`;
    ctx.fillRect(barLeft, area.top + step, 10, 1);
  }
  ctx.strokeStyle = theme.axis; ctx.strokeRect(barLeft - 0.5, area.top - 0.5, 11, barHeight + 1);
  ctx.fillStyle = theme.text; ctx.textAlign = "left";
  for (const fraction of [0, 0.5, 1]) {
    const value = image.min + fraction * span;
    ctx.fillText(`${value >= 0 && settings.scale !== "absolute" ? "+" : ""}${value.toFixed(0)} dB`, barLeft + 16, area.bottom - fraction * barHeight + (fraction ? 4 : 0));
  }
  canvas._spectrogram = { settings, model, image, area, t0, t1, f0, f1 };
  if (hover && hover.x >= area.left && hover.x <= area.right && hover.y >= area.top && hover.y <= area.bottom) {
    const column = Math.max(0, Math.min(model.columns.length - 1, Math.floor((hover.x - area.left) / (area.right - area.left) * model.columns.length)));
    const frequency = f0 + (area.bottom - hover.y) / (area.bottom - area.top) * (f1 - f0);
    const nearest = model.frequencies.reduce((best, value, index) => Math.abs(value - frequency) < Math.abs(model.frequencies[best] - frequency) ? index : best, 0);
    const value = image.db[column][nearest];
    const label = `${model.times[column].toFixed(1)} s  ${model.frequencies[nearest].toFixed(2)} Hz  ${value >= 0 && settings.scale !== "absolute" ? "+" : ""}${value.toFixed(1)} dB`;
    ctx.strokeStyle = "rgba(255,255,255,.9)";
    ctx.strokeRect(area.left + column / model.columns.length * (area.right - area.left), py(model.frequencies[nearest] + model.rowHz / 2),
      (area.right - area.left) / model.columns.length, (area.bottom - area.top) * model.rowHz / (f1 - f0));
    ctx.font = "11px ui-monospace, monospace";
    const textWidth = ctx.measureText(label).width + 10;
    const x = Math.min(Math.max(hover.x + 10, area.left), area.right - textWidth);
    ctx.fillStyle = "rgba(10,14,13,.88)"; ctx.fillRect(x, area.top + 4, textWidth, 18);
    ctx.fillStyle = "#e8efec"; ctx.textAlign = "left"; ctx.fillText(label, x + 5, area.top + 16);
  }
  return { model, image };
}

if (typeof module !== "undefined") module.exports = {
  SPECTROGRAM_DEFAULTS, SPECTROGRAM_SIGNALS, SPECTROGRAM_SCALES, SPECTROGRAM_STORAGE_KEY,
  validateSpectrogramSettings, computeSpectrogram, spectrogramImage, formatSpectrogramSummary,
};
