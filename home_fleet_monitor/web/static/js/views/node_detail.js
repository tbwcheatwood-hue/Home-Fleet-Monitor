/* Node Detail — synced history charts, min/avg/max, per-GPU process drawer. */

import {
  state,
  esc,
  fmtPct,
  fmtMib,
  fmtNum,
  fmtUptime,
  stateClass,
  patchText,
  patchWidth,
  isNum,
  sparkFor,
} from "../state.js";
import { apiGet, apiPost } from "../api.js";
import { createChart, redrawSparklines } from "../charts.js";

const RANGES = ["live", "15m", "1h", "6h", "24h", "7d"];

let root = null;
let ctxRef = null;
let charts = [];
let nodeId = "self";
let range = "15m";
let historyPoints = [];
let historySeries = [];
let mergedStats = null;
let gpuIndex = "all";
let timer = null;

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  nodeId = ctx.param || "self";
  range = state.prefs.range || "15m";
  if (range === "live") range = "15m";
  historyPoints = [];
  historySeries = [];
  mergedStats = null;
  gpuIndex = "all";

  el.innerHTML = `
    <header class="view-head">
      <div class="head-left">
        <h2>Node Detail</h2>
        <p class="view-sub" data-role="sub">—</p>
      </div>
      <div class="head-right">
        <label class="field-label" for="node-picker">Node</label>
        <select id="node-picker" class="select" data-role="picker"></select>
        <label class="field-label" for="gpu-picker">GPU</label>
        <select id="gpu-picker" class="select" data-role="gpu-picker" disabled></select>
      </div>
    </header>

    <div class="detail-meta" data-role="meta">
      <span data-role="uptime">uptime —</span>
      <span data-role="cpu">cpu —</span>
      <span data-role="ram">ram —</span>
      <span data-role="gpu-count">— gpus</span>
    </div>

    <nav class="segmented" data-role="ranges" aria-label="History range">
      ${RANGES.map(
        (r) =>
          `<button type="button" class="seg${r === range ? " active" : ""}" data-range="${r}">${
            r === "live" ? "Live" : r
          }</button>`
      ).join("")}
    </nav>

    <div class="chart-grid">
      ${chartCard("temp", "GPU temperature", "°C", "var(--state-warn)")}
      ${chartCard("power", "GPU power", "W", "var(--accent-primary)")}
      ${chartCard("util", "GPU utilisation", "%", "var(--state-ok)")}
      ${chartCard("vram", "VRAM used", "MiB", "var(--accent-primary)")}
    </div>

    <section class="panel" data-role="stats-panel">
      <h3>Window statistics</h3>
      <div class="stats-grid" data-role="stats"></div>
    </section>

    <section class="panel">
      <h3>GPU processes</h3>
      <p class="panel-sub">Unload or kill a process only on this machine. Two clicks confirm.</p>
      <div data-role="processes"></div>
    </section>`;

  const picker = el.querySelector('[data-role="picker"]');
  if (picker) picker.addEventListener("change", () => ctx.navigate("node", picker.value));

  const gpuPicker = el.querySelector('[data-role="gpu-picker"]');
  if (gpuPicker) {
    gpuPicker.addEventListener("change", () => {
      gpuIndex = gpuPicker.value;
      drawHistory();
      renderStats(selectedStats() || mergedStats || {});
    });
  }

  el.querySelectorAll("[data-range]").forEach((button) => {
    button.addEventListener("click", () => setRange(button.dataset.range));
  });

  charts = [
    createChart(el.querySelector('[data-chart="temp"]'), { label: "°C", unit: "°C", color: "var(--state-warn)", decimals: 1 }),
    createChart(el.querySelector('[data-chart="power"]'), { label: "W", unit: "W", color: "var(--accent-primary)", decimals: 1 }),
    createChart(el.querySelector('[data-chart="util"]'), { label: "%", unit: "%", color: "var(--state-ok)", decimals: 0 }),
    createChart(el.querySelector('[data-chart="vram"]'), { label: "MiB", unit: "", color: "var(--accent-primary)", decimals: 0 }),
  ].filter(Boolean);

  paintPicker(state);
  paintLive(state);
  loadRange(range);
  timer = setInterval(() => {
    if (range === "live") paintLive(state);
  }, 1000);
}

function chartCard(key, title, unit, color) {
  return `
    <section class="panel chart-card">
      <header class="chart-head">
        <h3>${esc(title)} <span class="unit">${esc(unit)}</span></h3>
        <span class="chart-latest" data-role="latest-${key}">—</span>
      </header>
      <div class="chart-host" data-chart="${key}" data-color="${color}"></div>
    </section>`;
}

function setRange(next) {
  range = next;
  state.prefs.range = next;
  if (!root) return;
  root.querySelectorAll("[data-range]").forEach((b) => b.classList.toggle("active", b.dataset.range === next));
  if (next === "live") {
    historyPoints = [];
    paintLive(state);
    return;
  }
  loadRange(next);
}

async function loadRange(key) {
  if (!root) return;
  const query = `/api/v2/history?range=${encodeURIComponent(key)}&node=${encodeURIComponent(nodeId)}`;
  try {
    const payload = await apiGet(query, { timeout: 8000 });
    historyPoints = Array.isArray(payload && payload.points) ? payload.points : [];
    historySeries = Array.isArray(payload && payload.series) ? payload.series : [];
    mergedStats = (payload && payload.stats) || null;
    paintGpuPicker();
    drawHistory();
    renderStats(selectedStats() || mergedStats || {});
    const sub = root.querySelector('[data-role="sub"]');
    if (sub) {
      patchText(
        sub,
        historyPoints.length
          ? `${historyPoints.length} points · ${payload.bucket_seconds || "?"}s buckets · ${key}`
          : `No history yet for ${key}. The black box fills as the hub samples.`
      );
    }
  } catch (err) {
    const sub = root.querySelector('[data-role="sub"]');
    if (sub) patchText(sub, `History unavailable: ${err.message}`);
    drawLive();
  }
}

function selectedPoints() {
  if (gpuIndex === "all") return historyPoints;
  const series = historySeries.find((s) => String(s.gpu_index) === String(gpuIndex));
  return series && Array.isArray(series.points) ? series.points : [];
}

function selectedStats() {
  if (gpuIndex === "all") return null;
  const series = historySeries.find((s) => String(s.gpu_index) === String(gpuIndex));
  return series && series.stats ? series.stats : null;
}

function paintGpuPicker() {
  const picker = root && root.querySelector('[data-role="gpu-picker"]');
  if (!picker) return;
  const options = ["all", ...historySeries.map((s) => String(s.gpu_index))];
  const signature = options.join("|");
  if (picker.dataset.sig !== signature) {
    picker.dataset.sig = signature;
    picker.innerHTML = options
      .map((value) => `<option value="${esc(value)}">${value === "all" ? "All GPUs" : `GPU ${esc(value)}`}</option>`)
      .join("");
  }
  if (!options.includes(gpuIndex)) gpuIndex = "all";
  picker.value = gpuIndex;
  picker.disabled = options.length <= 1;
}

function drawHistory() {
  if (!charts.length) return;
  const points = selectedPoints();
  const ts = points.map((p) => p.ts);
  const series = [
    points.map((p) => (isNum(p.gpu_temp_c) ? p.gpu_temp_c : null)),
    points.map((p) => (isNum(p.gpu_power_w) ? p.gpu_power_w : null)),
    points.map((p) => (isNum(p.gpu_util_pct) ? p.gpu_util_pct : null)),
    points.map((p) => (isNum(p.vram_used_mib) ? p.vram_used_mib : null)),
  ];
  charts.forEach((chart, index) => chart && chart.setData(ts, series[index]));
  latestLabels(series);
}

function activeGpu() {
  const telemetry = state.telemetry || {};
  const gpus = Array.isArray(telemetry.gpus) ? telemetry.gpus : [];
  if (gpuIndex === "all") return { gpu: gpus[0], index: 0 };
  const index = Number(gpuIndex);
  const match = gpus.find((g) => Number(g.index) === index);
  return { gpu: match || gpus[0], index: Number.isFinite(index) ? index : 0 };
}

function drawLive() {
  if (charts.length < 4) return;
  const active = activeGpu();
  const gpu = active.gpu || {};
  const index = active.index;
  const points = sparkFor(`temp-${index}`).map((value, i, arr) => ({
    ts: Math.floor(Date.now() / 1000) - (arr.length - 1 - i),
    gpu_temp_c: value,
  }));
  charts[0].setData(points.map((p) => p.ts), points.map((p) => p.gpu_temp_c));
  charts[1].setData(
    points.map((p) => p.ts),
    points.map(() => (isNum(gpu.power_w) ? gpu.power_w : null))
  );
  charts[2].setData(
    points.map((p) => p.ts),
    sparkFor(`util-${index}`).slice(-points.length)
  );
  charts[3].setData(
    points.map((p) => p.ts),
    points.map(() => (isNum(gpu.mem_used_mib) ? gpu.mem_used_mib : null))
  );
}

function latestLabels(series) {
  ["temp", "power", "util", "vram"].forEach((key, index) => {
    const el = root && root.querySelector(`[data-role="latest-${key}"]`);
    if (!el) return;
    const values = series[index].filter((v) => isNum(v));
    const last = values.length ? values[values.length - 1] : null;
    const suffix = key === "temp" ? " °C" : key === "power" ? " W" : key === "util" ? "%" : " MiB";
    patchText(el, isNum(last) ? `${last.toFixed(key === "vram" ? 0 : 0)}${suffix}` : "—");
  });
}

function renderStats(stats) {
  const host = root && root.querySelector('[data-role="stats"]');
  if (!host) return;
  if (!stats || !Object.keys(stats).length) {
    host.innerHTML = '<p class="empty-state">No window statistics yet.</p>';
    return;
  }
  const labels = {
    cpu_pct: "CPU %",
    ram_pct: "RAM %",
    gpu_temp_c: "GPU temp",
    gpu_power_w: "GPU power",
    gpu_util_pct: "GPU util",
    vram_used_mib: "VRAM",
  };
  host.innerHTML = Object.entries(stats)
    .map(([key, entry]) => {
      if (!entry || typeof entry !== "object") return "";
      return `<div class="stat-cell">
        <span class="stat-key">${esc(labels[key] || key)}</span>
        <span class="stat-vals">
          <span class="stat-min"><b>${fmtNum(entry.min)}</b><small>min</small></span>
          <span class="stat-avg"><b>${fmtNum(entry.avg)}</b><small>avg</small></span>
          <span class="stat-max"><b>${fmtNum(entry.max)}</b><small>max</small></span>
        </span>
      </div>`;
    })
    .join("");
}

/* ------------------------------------------------------------------ */
/* live paint                                                          */
/* ------------------------------------------------------------------ */

export function update(model) {
  if (!root) return;
  paintPicker(model);
  paintLive(model);
  if (range !== "live") {
    /* keep the charts stable; history is explicit */
  } else {
    drawLive();
  }
}

function paintPicker(model) {
  const picker = root && root.querySelector('[data-role="picker"]');
  if (!picker) return;
  const nodes = Array.isArray(model.nodes) ? model.nodes.slice() : [];
  if (!nodes.some((n) => n.id === "self")) {
    nodes.unshift({ id: "self", label: (model.telemetry && model.telemetry.instance && model.telemetry.instance.label) || "this machine" });
  }
  const nextSig = nodes.map((n) => n.id).join("|");
  if (picker.dataset.sig !== nextSig) {
    picker.dataset.sig = nextSig;
    picker.innerHTML = nodes
      .map((n) => `<option value="${esc(n.id)}">${esc(n.label || n.id)}</option>`)
      .join("");
  }
  if (picker.value !== nodeId) picker.value = nodeId;
}

function paintLive(model) {
  if (!root) return;
  const node = (Array.isArray(model.nodes) ? model.nodes : []).find((n) => n && n.id === nodeId);
  const snapshot = nodeId === "self" ? model.telemetry : node && node.snapshot;
  const system = (snapshot && snapshot.system) || {};
  const gpus = (snapshot && Array.isArray(snapshot.gpus)) ? snapshot.gpus : [];

  patchText(root.querySelector('[data-role="uptime"]'), `uptime ${fmtUptime(system.uptime_s)}`);
  patchText(root.querySelector('[data-role="cpu"]'), `cpu ${fmtPct(system.cpu_pct)}`);
  patchText(root.querySelector('[data-role="ram"]'), `ram ${fmtPct(system.ram_pct)}`);
  patchText(root.querySelector('[data-role="gpu-count"]'), `${gpus.length} gpu${gpus.length === 1 ? "" : "s"}`);

  const liveGpu = activeGpu().gpu;
  const tempEl = root.querySelector('[data-role="latest-temp"]');
  if (tempEl && liveGpu) {
    patchText(tempEl, isNum(liveGpu.temp_c) ? `${liveGpu.temp_c.toFixed(0)} °C` : "—");
  }
  const powerEl = root.querySelector('[data-role="latest-power"]');
  if (powerEl && liveGpu) {
    patchText(powerEl, isNum(liveGpu.power_w) ? `${liveGpu.power_w.toFixed(0)} W` : "—");
  }
  const utilEl = root.querySelector('[data-role="latest-util"]');
  if (utilEl && liveGpu) {
    patchText(utilEl, isNum(liveGpu.util_pct) ? `${liveGpu.util_pct.toFixed(0)}%` : "—");
  }
  const vramEl = root.querySelector('[data-role="latest-vram"]');
  if (vramEl && liveGpu) {
    patchText(vramEl, isNum(liveGpu.mem_used_mib) ? `${liveGpu.mem_used_mib.toFixed(0)} MiB` : "—");
  }

  paintProcesses(gpus, nodeId === "self");
  redrawSparklines();
}

function paintProcesses(gpus, canKill) {
  const host = root && root.querySelector('[data-role="processes"]');
  if (!host) return;
  const rows = [];
  gpus.forEach((gpu) => {
    (Array.isArray(gpu.processes) ? gpu.processes : []).forEach((proc) => {
      rows.push({ gpu: gpu.index, gpuName: gpu.name, ...proc });
    });
  });
  const sig = rows.map((r) => `${r.gpu}:${r.pid}`).join("|") + `:${canKill}`;
  if (host.dataset.sig !== sig) {
    host.dataset.sig = sig;
    if (!rows.length) {
      host.innerHTML = '<p class="empty-state">No compute processes reported on this node.</p>';
      return;
    }
    host.innerHTML = `
      <table class="proc-table">
        <thead><tr><th>GPU</th><th>PID</th><th>Process</th><th>VRAM</th><th>Type</th><th></th></tr></thead>
        <tbody>
          ${rows
            .map(
              (r) => `<tr data-pid="${r.pid}" data-gpu="${r.gpu}">
                <td>${esc(r.gpuName || r.gpu)}</td>
                <td class="mono">${esc(r.pid)}</td>
                <td class="mono">${esc(r.name)}</td>
                <td class="mono">${isNum(r.vram_mib) ? fmtMib(r.vram_mib) : "—"}</td>
                <td>${esc(r.type || "—")}</td>
                <td class="right">
                  ${
                    canKill
                      ? `<button class="btn btn-danger" type="button" data-kill="${r.pid}" data-gpu-index="${r.gpu}">Unload / Kill</button>`
                      : '<span class="muted">remote</span>'
                  }
                </td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>`;
    host.querySelectorAll("[data-kill]").forEach((button) => {
      button.addEventListener("click", () => armKill(button));
    });
  }
}

function armKill(button) {
  const pid = button.dataset.kill;
  const gpuIndex = button.dataset.gpuIndex;
  if (button.dataset.armed === "true") {
    executeKill(button, pid, gpuIndex);
    return;
  }
  if (button.__armTimer) clearTimeout(button.__armTimer);
  button.dataset.armed = "true";
  button.textContent = `Confirm kill ${pid}`;
  button.__armTimer = setTimeout(() => {
    button.dataset.armed = "false";
    button.textContent = "Unload / Kill";
  }, 4000);
}

async function executeKill(button, pid, gpuIndex) {
  if (button.__armTimer) clearTimeout(button.__armTimer);
  button.disabled = true;
  button.textContent = "Killing…";
  try {
    const result = await apiPost(
      `/api/v2/telemetry/gpus/${encodeURIComponent(gpuIndex)}/processes/${encodeURIComponent(pid)}/kill`,
      {}
    );
    button.textContent = result && result.ok ? "Killed" : (result && result.message) || "Refused";
  } catch (err) {
    button.textContent = err.message || "Failed";
  } finally {
    setTimeout(() => {
      button.disabled = false;
      button.dataset.armed = "false";
      button.textContent = "Unload / Kill";
    }, 2500);
  }
}

export function onRoute(el, param) {
  if (!param || param === nodeId) return;
  nodeId = param;
  gpuIndex = "all";
  historySeries = [];
  const picker = el.querySelector('[data-role="picker"]');
  if (picker) picker.value = nodeId;
  if (range !== "live") loadRange(range);
  paintGpuPicker();
  paintLive(state);
}

export function destroy() {
  if (timer) clearInterval(timer);
  timer = null;
  charts.forEach((chart) => chart && chart.destroy());
  charts = [];
  root = null;
  ctxRef = null;
  historyPoints = [];
  historySeries = [];
  mergedStats = null;
  gpuIndex = "all";
}
