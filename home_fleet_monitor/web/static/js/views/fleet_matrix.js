/* Fleet Matrix — dense single-screen node grid with per-GPU strips. */

import {
  state,
  esc,
  fmtPct,
  fmtUptime,
  fmtMib,
  fmtNum,
  fmtAge,
  stateClass,
  patchText,
  patchWidth,
  patchHidden,
  sparkFor,
  isNum,
} from "../state.js";
import { sparkline } from "../charts.js";

let root = null;
let ctxRef = null;
let signature = "";

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  el.innerHTML = `
    <header class="view-head">
      <div>
        <h2>Fleet Matrix</h2>
        <p class="view-sub">Every node, one heartbeat. Click a node to open its detail.</p>
      </div>
      <button class="btn btn-quiet" type="button" data-action="scan">Scan LAN</button>
    </header>
    <div class="matrix-grid" data-role="grid"></div>
    <p class="empty-state" data-role="empty" hidden>
      No peers configured yet. Use Scan LAN to find other monitors on this network.
    </p>`;

  const scan = el.querySelector('[data-action="scan"]');
  if (scan) {
    scan.addEventListener("click", async () => {
      scan.disabled = true;
      scan.textContent = "Scanning…";
      try {
        const payload = await import("../api.js").then((m) => m.apiPost("/api/v2/nodes/discover", {}));
        const found = Array.isArray(payload && payload.nodes) ? payload.nodes.length : 0;
        scan.textContent = found ? `Found ${found}` : "No new peers";
      } catch (err) {
        scan.textContent = "Scan failed";
      } finally {
        setTimeout(() => {
          scan.disabled = false;
          scan.textContent = "Scan LAN";
        }, 2500);
      }
    });
  }

  build(state);
}

function nodesFor(model) {
  const list = Array.isArray(model && model.nodes) ? model.nodes : [];
  const telemetry = model && model.telemetry;
  const hasSelf = list.some((n) => n && n.id === "self");
  if (!hasSelf && telemetry) {
    const instance = telemetry.instance || {};
    list.unshift({
      id: "self",
      label: instance.label || instance.hostname || "this machine",
      online: true,
      last_seen_s: 0,
      snapshot: telemetry,
    });
  }
  if (!hasSelf && !telemetry) {
    list.unshift({ id: "self", label: "this machine", online: false, last_seen_s: null, snapshot: null });
  }
  return list;
}

function build(model) {
  const grid = root.querySelector('[data-role="grid"]');
  const empty = root.querySelector('[data-role="empty"]');
  const nodes = nodesFor(model);
  if (empty) empty.hidden = nodes.length > 1;

  const nextSignature = nodes.map((n) => n.id).join("|");
  if (nextSignature !== signature) {
    signature = nextSignature;
    grid.innerHTML = nodes.map(cardMarkup).join("");
    grid.querySelectorAll("[data-node]").forEach((card) => {
      card.addEventListener("click", (event) => {
        if (event.target.closest("button")) return;
        if (ctxRef) ctxRef.navigate("node", card.dataset.node);
      });
      card.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          if (ctxRef) ctxRef.navigate("node", card.dataset.node);
        }
      });
    });
  }
  paint(model, nodes);
}

function cardMarkup(node) {
  const label = node.label || node.id;
  const online = node.online !== false;
  return `
    <article class="node-card" data-node="${esc(node.id)}" tabindex="0"
             data-online="${online ? "true" : "false"}">
      <header class="node-head">
        <h3 class="node-title">${esc(label)}</h3>
        <span class="os-badge" data-role="os">—</span>
        <span class="node-state" data-role="state">—</span>
      </header>
      <div class="node-meta">
        <span data-role="uptime">uptime —</span>
        <span data-role="seen">—</span>
      </div>
      <div class="spark-row">
        <span class="metric-label">CPU</span>
        <span class="metric-value" data-role="cpu">—</span>
        <canvas class="spark" data-spark="cpu-${esc(node.id)}" data-role="cpu-spark"></canvas>
      </div>
      <div class="spark-row">
        <span class="metric-label">RAM</span>
        <span class="metric-value" data-role="ram">—</span>
        <canvas class="spark" data-spark="ram-${esc(node.id)}" data-role="ram-spark"></canvas>
      </div>
      <div class="gpu-strips" data-role="gpus"></div>
    </article>`;
}

function snapshotFor(node, model) {
  if (node && node.id === "self") return (model && model.telemetry) || node.snapshot || null;
  return (node && node.snapshot) || null;
}

function paint(model, nodes) {
  if (!root) return;
  for (const node of nodes) {
    const card = root.querySelector(`.node-card[data-node="${cssEscape(node.id)}"]`);
    if (!card) continue;
    const snapshot = snapshotFor(node, model);
    const system = (snapshot && snapshot.system) || {};
    const gpus = (snapshot && Array.isArray(snapshot.gpus)) ? snapshot.gpus : [];
    const online = node.online !== false && Boolean(snapshot);

    card.dataset.online = online ? "true" : "false";
    patchText(card.querySelector('[data-role="state"]'), online ? "online" : "offline");
    patchText(card.querySelector('[data-role="os"]'), osLabel(system));
    patchText(card.querySelector('[data-role="uptime"]'), `uptime ${fmtUptime(system.uptime_s)}`);
    patchText(
      card.querySelector('[data-role="seen"]'),
      node.id === "self" ? "live sample" : `seen ${fmtAge(node.last_seen_s)}`
    );

    const cpu = isNum(system.cpu_pct) ? system.cpu_pct : null;
    const ram = isNum(system.ram_pct) ? system.ram_pct : null;
    const cpuEl = card.querySelector('[data-role="cpu"]');
    const ramEl = card.querySelector('[data-role="ram"]');
    patchText(cpuEl, fmtPct(cpu));
    patchText(ramEl, fmtPct(ram));
    if (cpuEl) cpuEl.dataset.state = stateClass(cpu, 70, 90);
    if (ramEl) ramEl.dataset.state = stateClass(ram, 75, 92);

    const cpuSpark = card.querySelector('[data-role="cpu-spark"]');
    const ramSpark = card.querySelector('[data-role="ram-spark"]');
    if (node.id === "self") {
      drawSpark(cpuSpark, sparkFor("cpu"), `${cssVar("--accent-primary", "#6cb4ee")}`);
      drawSpark(ramSpark, sparkFor("ram"), `${cssVar("--state-ok", "#4cc9b0")}`);
    } else {
      drawSpark(cpuSpark, []);
      drawSpark(ramSpark, []);
    }

    paintGpus(card, gpus);
  }
}

function paintGpus(card, gpus) {
  const host = card.querySelector('[data-role="gpus"]');
  if (!host) return;
  const usable = gpus.filter((g) => g && g.available);
  const nextSig = usable.map((g) => `${g.index}`).join(",");
  if (host.dataset.sig !== nextSig) {
    host.dataset.sig = nextSig;
    host.innerHTML = usable.length
      ? usable.map((g) => gpuMarkup(g)).join("")
      : '<p class="gpu-none">No GPU telemetry reported</p>';
  }
  usable.forEach((gpu) => {
    const row = host.querySelector(`.gpu-strip[data-gpu="${gpu.index}"]`);
    if (!row) return;
    patchText(row.querySelector('[data-role="gpu-name"]'), gpu.name || `GPU ${gpu.index}`);
    patchText(row.querySelector('[data-role="gpu-temp"]'), isNum(gpu.temp_c) ? `${gpu.temp_c.toFixed(0)} °C` : "—");
    patchText(row.querySelector('[data-role="gpu-fan"]'), isNum(gpu.fan_pct) ? `${gpu.fan_pct.toFixed(0)}% fan` : "fan —");
    patchText(row.querySelector('[data-role="gpu-power"]'), isNum(gpu.power_w) ? `${gpu.power_w.toFixed(0)} W` : "— W");
    patchText(row.querySelector('[data-role="gpu-util"]'), isNum(gpu.util_pct) ? `${gpu.util_pct.toFixed(0)}%` : "—");
    patchText(
      row.querySelector('[data-role="gpu-vram-text"]'),
      isNum(gpu.mem_used_mib) && isNum(gpu.mem_total_mib)
        ? `${fmtMib(gpu.mem_used_mib)} / ${fmtMib(gpu.mem_total_mib)}`
        : "VRAM —"
    );
    patchWidth(row.querySelector('[data-role="vram-used"]'), isNum(gpu.vram_used_pct) ? gpu.vram_used_pct : 0);
    const vramBar = row.querySelector(".vram-bar");
    if (vramBar) vramBar.dataset.state = stateClass(gpu.vram_used_pct, 85, 95);
    const tempEl = row.querySelector('[data-role="gpu-temp"]');
    if (tempEl) tempEl.dataset.state = stateClass(gpu.temp_c, 80, 90);
    const model = (gpu.model || null) || modelBadge(gpu);
    patchText(row.querySelector('[data-role="gpu-model"]'), model || "idle");
  });
  if (host.dataset.sig === "" && !usable.length) {
    if (!host.textContent.trim()) host.innerHTML = '<p class="gpu-none">No GPU telemetry reported</p>';
  }
}

function modelBadge(gpu) {
  const list = state.telemetry && Array.isArray(state.telemetry.models) ? state.telemetry.models : [];
  const loaded = list.filter((m) => m && m.state === "loaded");
  if (!loaded.length) return null;
  const pick = loaded[gpu.index % loaded.length];
  return pick ? pick.model : null;
}

function gpuMarkup(gpu) {
  return `
    <div class="gpu-strip" data-gpu="${gpu.index}">
      <div class="gpu-line">
        <span class="gpu-name" data-role="gpu-name">${esc(gpu.name || `GPU ${gpu.index}`)}</span>
        <span class="gpu-temp" data-role="gpu-temp">—</span>
        <span class="gpu-fan" data-role="gpu-fan">—</span>
        <span class="gpu-power" data-role="gpu-power">—</span>
        <span class="gpu-util" data-role="gpu-util">—</span>
      </div>
      <div class="vram-bar" data-state="">
        <span class="vram-fill" data-role="vram-used"></span>
      </div>
      <div class="gpu-line gpu-line-sub">
        <span class="gpu-vram" data-role="gpu-vram-text">VRAM —</span>
        <span class="gpu-model" data-role="gpu-model">idle</span>
      </div>
    </div>`;
}

function osLabel(system) {
  if (!system || !system.os_name) return "—";
  const name = String(system.os_name).replace(/^Microsoft\s+/, "");
  const version = system.os_version ? ` ${String(system.os_version).split(" ")[0]}` : "";
  return `${name}${version}`.trim();
}

function drawSpark(canvas, values, color) {
  if (!canvas) return;
  canvas.__hfmSparkData = values;
  canvas.__hfmSparkOpts = { color, fill: true };
  sparkline(canvas, values, canvas.__hfmSparkOpts);
}

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name);
  return (value || "").trim() || fallback;
}

function cssEscape(value) {
  return String(value).replace(/["\\]/g, "\\$&");
}

export function update(model) {
  if (!root) return;
  build(model);
}

export function onRoute() {
  /* no per-node route for this view */
}

export function destroy() {
  root = null;
  ctxRef = null;
  signature = "";
}
