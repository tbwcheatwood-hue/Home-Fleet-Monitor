/* Topology — zoomable map of fleet nodes plus discovered devices. */

import { esc } from "../state.js";
import { apiGet, apiPost, apiPut } from "../api.js";

const NODE_W = 176;
const NODE_H = 92;

let root = null;
let ctxRef = null;
let graph = { devices: [], links: [], facets: {}, hidden: 0 };
let filters = { subnet: "", vlan: "", site: "", connection: "" };
let layers = { physical: true, tailscale: true, ai: true, hypervisor: true };
let presets = [];
let layouts = [];
let selectedId = null;
let arranging = false;
let view = { x: 24, y: 16, k: 1 };
let pointer = null;
let timer = null;
let settings = {
  lan: false, docker: false, proxmox: false, iot: false, tailscale: false, ai: false,
  probes: true, mcp_enabled: false,
};

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  selectedId = ctx.param || null;
  el.innerHTML = `
    <header class="view-head">
      <div>
        <h2>Topology</h2>
        <p class="view-sub">Fleet nodes, discovered devices and the links between them. Drag to place, scroll to zoom.</p>
      </div>
      <div class="topo-actions">
        <button class="btn btn-quiet" type="button" data-scan="lan">Scan LAN</button>
        <button class="btn btn-quiet" type="button" data-scan="docker">Docker</button>
        <button class="btn btn-quiet" type="button" data-scan="proxmox">Proxmox</button>
        <button class="btn btn-quiet" type="button" data-scan="iot">IoT</button>
        <button class="btn btn-quiet" type="button" data-scan="tailscale">Tailscale</button>
        <button class="btn btn-quiet" type="button" data-scan="ai">Local AI</button>
      </div>
    </header>
    <p class="panel-sub" data-role="scan-note"></p>
    <div class="topo-filters">
      <label>Subnet <select class="select" data-filter="subnet"></select></label>
      <label>VLAN <select class="select" data-filter="vlan"></select></label>
      <label>Site <select class="select" data-filter="site"></select></label>
      <label>Link <select class="select" data-filter="connection"></select></label>
      <button class="btn btn-quiet" type="button" data-action="zoom-in">Zoom in</button>
      <button class="btn btn-quiet" type="button" data-action="zoom-out">Zoom out</button>
      <button class="btn btn-quiet" type="button" data-action="zoom-reset">Reset</button>
      <label>Layout <select class="select" data-role="layout"></select></label>
      <label class="check-row"><input type="checkbox" data-role="layout-force"> Force rearrange all</label>
      <button class="btn btn-quiet" type="button" data-action="apply-layout">Apply layout</button>
      <button class="btn btn-quiet" type="button" data-action="save-layout">Save layout</button>
      <label class="check-row"><input type="checkbox" data-layer="physical" checked> LAN</label>
      <label class="check-row"><input type="checkbox" data-layer="tailscale" checked> Tailscale</label>
      <label class="check-row"><input type="checkbox" data-layer="ai" checked> Local AI</label>
      <label class="check-row"><input type="checkbox" data-layer="hypervisor" checked> Hypervisor</label>
    </div>
    <div class="topo-layout">
      <aside class="panel topo-side">
        <h3>Discovery</h3>
        <label class="check-row"><input type="checkbox" data-setting="lan"> LAN sweep</label>
        <label class="check-row"><input type="checkbox" data-setting="docker"> Docker import</label>
        <label class="check-row"><input type="checkbox" data-setting="proxmox"> Proxmox import</label>
        <label class="check-row"><input type="checkbox" data-setting="iot"> IoT bridges</label>
        <label class="check-row"><input type="checkbox" data-setting="tailscale"> Tailscale mesh</label>
        <label class="check-row"><input type="checkbox" data-setting="ai"> Local AI probe</label>
        <label class="check-row"><input type="checkbox" data-setting="probes"> Ping / port / health</label>
        <label class="check-row"><input type="checkbox" data-setting="mcp_enabled"> MCP on loopback</label>
        <p class="panel-sub" data-role="importer-note"></p>
        <button class="btn btn-quiet" type="button" data-action="rerun-names">Re-run auto-naming</button>
        <h3>Add device</h3>
        <input class="input" data-role="new-name" placeholder="Name" autocomplete="off">
        <input class="input" data-role="new-ip" placeholder="IP address" autocomplete="off">
        <button class="btn" type="button" data-action="add-device">Add to canvas</button>
        <p class="panel-sub" data-role="hidden-note"></p>
      </aside>
      <div class="topo-stage" data-role="stage">
        <svg class="topo-svg" data-role="svg" role="img" aria-label="Network topology"></svg>
      </div>
      <aside class="panel topo-drawer" data-role="drawer" hidden></aside>
    </div>`;

  el.querySelectorAll("[data-scan]").forEach((button) => {
    button.addEventListener("click", () => runScan(button));
  });
  el.querySelectorAll("[data-filter]").forEach((select) => {
    select.addEventListener("change", () => {
      filters[select.dataset.filter] = select.value;
      paint();
    });
  });
  el.querySelector('[data-action="zoom-in"]').addEventListener("click", () => zoomBy(1.15));
  el.querySelector('[data-action="zoom-out"]').addEventListener("click", () => zoomBy(0.87));
  el.querySelector('[data-action="zoom-reset"]').addEventListener("click", () => {
    view = { x: 24, y: 16, k: 1 };
    paint();
  });
  el.querySelectorAll("[data-layer]").forEach((input) => {
    input.addEventListener("change", () => {
      layers[input.dataset.layer] = input.checked;
      paint();
    });
  });
  el.querySelector('[data-action="add-device"]').addEventListener("click", addDevice);
  el.querySelector('[data-action="apply-layout"]').addEventListener("click", applyLayout);
  el.querySelector('[data-action="save-layout"]').addEventListener("click", saveLayout);
  el.querySelector('[data-action="rerun-names"]').addEventListener("click", rerunNames);
  el.querySelectorAll("[data-setting]").forEach((input) => {
    input.addEventListener("change", () => saveSetting(input));
  });
  const svg = el.querySelector("[data-role=svg]");
  svg.addEventListener("pointerdown", onPointerDown);
  svg.addEventListener("pointermove", onPointerMove);
  svg.addEventListener("pointerup", onPointerUp);
  svg.addEventListener("pointercancel", onPointerUp);
  svg.addEventListener("wheel", onWheel, { passive: false });

  loadSettings();
  loadPresets();
  loadLayouts();
  refresh();
  timer = setInterval(refresh, 8000);
}

export function update(model) {
  if (!root || pointer || arranging) return;
  const nodes = (model && model.nodes) || [];
  let changed = false;
  (graph.devices || []).forEach((device) => {
    if (!device.fleet_node_id) return;
    const node = nodes.find((item) => item && item.id === device.fleet_node_id);
    if (!node) return;
    const status = node.online ? (node.stale ? "degraded" : "online") : "offline";
    if (device.status !== status) {
      device.status = status;
      if (status === "offline") device.alert = device.alert || "offline";
      changed = true;
    }
  });
  if (changed) patchLiveStatus();
}

export function onRoute(_el, param) {
  selectedId = param || null;
  paint();
}

export function destroy() {
  if (timer) clearInterval(timer);
  timer = null;
  pointer = null;
  arranging = false;
  root = null;
  ctxRef = null;
}

async function refresh() {
  if (!root || arranging || pointer) return;
  try {
    const payload = await apiGet("/api/v2/topology/graph");
    if (!root) return;
    graph = payload || graph;
    fillFilters();
    paint();
  } catch (err) {
    note(err && err.status === 503 ? "Topology is off in agent mode." : (err.message || "Topology unavailable"));
  }
}

async function loadSettings() {
  try {
    const payload = await apiGet("/api/v2/topology/settings");
    settings = (payload && payload.settings) || settings;
    if (!root) return;
    root.querySelectorAll("[data-setting]").forEach((input) => {
      input.checked = Boolean(settings[input.dataset.setting]);
    });
    const importers = (payload && payload.importers) || {};
    const mcp = (payload && payload.mcp) || {};
    const host = root.querySelector("[data-role=importer-note]");
    if (host) {
      const bits = [
        importers.docker_cli ? "Docker CLI found" : "Docker CLI not installed",
        importers.proxmox_configured ? "Proxmox token configured" : "Proxmox token not set",
        importers.zigbee_configured ? "Zigbee bridge set" : "Zigbee bridge not set",
        importers.zwave_configured ? "Z-Wave bridge set" : "Z-Wave bridge not set",
        importers.tailscale_cli ? "Tailscale CLI found" : "Tailscale CLI not installed",
        mcp.enabled ? "MCP enabled on /mcp" : "MCP off",
      ];
      host.textContent = bits.join(" · ");
    }
  } catch (_err) {
    /* settings stay at the last known values */
  }
}

async function saveSetting(input) {
  const body = {};
  body[input.dataset.setting] = input.checked;
  try {
    await apiPut("/api/v2/topology/settings", body);
    settings[input.dataset.setting] = input.checked;
  } catch (err) {
    input.checked = !input.checked;
    note(err.message || "Could not save that toggle");
  }
}

async function runScan(button) {
  const kind = button.dataset.scan;
  const previous = button.textContent;
  button.disabled = true;
  button.textContent = "Working…";
  try {
    const payload = await apiPost("/api/v2/topology/scans", { kind }, { timeout: 30000 });
    const count = (payload.created || 0) + (payload.updated || 0) + (payload.attached || 0);
    note(payload.message || `${kind}: ${count} devices`);
    await refresh();
  } catch (err) {
    note(err.message || `${kind} scan failed`);
  } finally {
    button.disabled = false;
    button.textContent = previous;
  }
}

async function addDevice() {
  const name = root.querySelector("[data-role=new-name]");
  const ip = root.querySelector("[data-role=new-ip]");
  try {
    const payload = await apiPost("/api/v2/topology/devices", {
      name: name.value.trim(),
      ip: ip.value.trim(),
      kind: "host",
    });
    name.value = "";
    ip.value = "";
    selectedId = payload.device && payload.device.id;
    await refresh();
  } catch (err) {
    note(err.message || "Could not add that device");
  }
}

function visibleDevices() {
  return (graph.devices || []).filter((device) => {
    if (filters.subnet && device.subnet !== filters.subnet) return false;
    if (filters.vlan && device.vlan !== filters.vlan) return false;
    if (filters.site && device.site !== filters.site) return false;
    if (filters.connection && device.connection !== filters.connection) return false;
    const owned = deviceLayers(device);
    return [...owned].some((name) => layers[name] !== false);
  });
}

function deviceLayers(device) {
  const owned = new Set(["physical"]);
  const meta = device.meta || {};
  const tailscale = meta.tailscale;
  if (device.connection === "tailscale" || tailscale) owned.add("tailscale");
  if (meta.layer === "ai" || aiLive(device)) owned.add("ai");
  if (meta.layer === "hypervisor" || ["vm", "lxc", "proxmox", "docker"].includes(device.kind)
      || ["docker", "proxmox"].includes(device.source)) {
    owned.add("hypervisor");
  }
  if (device.connection === "tailscale" && !device.fleet_node_id && !(device.ip && !String(device.ip).startsWith("100."))) {
    owned.delete("physical");
  }
  return owned;
}

function aiLive(device) {
  const ai = device.meta && device.meta.ai;
  if (!ai) return false;
  if (["lmstudio", "ollama", "comfyui"].some((name) => ai[name] && ai[name].ok)) return true;
  return (ai.custom || []).some((row) => row && row.ok);
}

function fillFilters() {
  if (!root) return;
  const facets = graph.facets || {};
  ["subnet", "vlan", "site", "connection"].forEach((key) => {
    const select = root.querySelector(`[data-filter="${key}"]`);
    if (!select) return;
    const values = facets[key === "connection" ? "connections" : `${key}s`] || facets[`${key}s`] || [];
    const options = ["", ...values];
    const signature = options.join("|");
    if (select.dataset.sig === signature) return;
    select.dataset.sig = signature;
    const labels = { "": "All" };
    select.innerHTML = options
      .map((value) => `<option value="${esc(value)}">${esc(labels[value] || value)}</option>`)
      .join("");
    select.value = options.includes(filters[key]) ? filters[key] : "";
    filters[key] = select.value;
  });
  const hidden = root.querySelector("[data-role=hidden-note]");
  if (hidden) hidden.textContent = graph.hidden ? `${graph.hidden} hidden device${graph.hidden === 1 ? "" : "s"}` : "";
}

function paint() {
  if (!root) return;
  paintCanvas();
  const drawer = root.querySelector("[data-role=drawer]");
  if (drawer && drawer.contains(document.activeElement)) patchDrawerStatus();
  else paintDrawer();
}

function paintCanvas() {
  const svg = root.querySelector("[data-role=svg]");
  if (!svg) return;
  const devices = visibleDevices();
  const ids = new Set(devices.map((device) => device.id));
  const index = new Map(devices.map((device, i) => [device.id, i]));
  const links = (graph.links || []).filter((link) => ids.has(link.src_id) && ids.has(link.dst_id) && linkVisible(link));
  const lines = links.map((link) => {
    const a = center(devices, index, link.src_id);
    const b = center(devices, index, link.dst_id);
    const style = linkStyle(link.kind);
    const label = link.label
      ? `<text class="topo-link-label" x="${(a.x + b.x) / 2}" y="${(a.y + b.y) / 2 - 4}">${esc(link.label)}</text>`
      : "";
    return `<line data-link="${esc(link.id)}" data-src="${esc(link.src_id)}" data-dst="${esc(link.dst_id)}" x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}" stroke="${style.color}" stroke-width="1.5" stroke-dasharray="${style.dash}"></line>${label}`;
  }).join("");
  const nodes = devices.map((device, i) => nodeMarkup(device, place(device, i))).join("");
  svg.innerHTML = `
    <defs>
      <pattern id="topo-grid" width="32" height="32" patternUnits="userSpaceOnUse">
        <path d="M 32 0 L 0 0 0 32" fill="none" stroke="var(--grid-line)" stroke-width="1"></path>
      </pattern>
    </defs>
    <g data-role="world">
      <rect class="topo-grid" data-role="grid" x="-400" y="-400" width="4800" height="3600" fill="url(#topo-grid)"></rect>
      ${lines}
      ${nodes}
    </g>`;
  applyTransform();
}

function nodeMarkup(device, at) {
  const selected = device.id === selectedId ? " topo-node-selected" : "";
  const latency = typeof device.latency_ms === "number" ? `${Math.round(device.latency_ms)} ms` : "—";
  const alert = device.alert ? device.alert : device.status || "unknown";
  return `
    <g class="topo-node${selected}" data-device="${esc(device.id)}" role="button" aria-label="${esc(device.name || "device")}" transform="translate(${at.x} ${at.y})">
      <rect class="topo-node-shape" width="${NODE_W}" height="${NODE_H}" rx="4"></rect>
      <circle class="topo-status" cx="16" cy="18" r="5" fill="${statusColor(device.status)}"></circle>
      <text class="topo-node-name" x="28" y="22">${esc(trim(device.name, 18))}</text>
      <text class="topo-node-meta" x="12" y="44">${esc(device.kind || "device")} · ${esc(device.connection || "lan")}${aiBadge(device) ? ` · ${esc(aiBadge(device))}` : ""}</text>
      <text class="topo-node-meta" x="12" y="62">${esc(device.ip || device.hostname || "no address")}</text>
      <text class="topo-node-meta" x="12" y="80">${esc(latency)} · ${esc(trim(alert, 22))}</text>
      <rect class="topo-lock" data-lock="${esc(device.id)}" x="${NODE_W - 28}" y="8" width="18" height="16" rx="2"></rect>
      <text class="topo-lock-label" data-lock="${esc(device.id)}" x="${NODE_W - 19}" y="20">${device.locked ? "L" : ""}</text>
    </g>`;
}

function paintDrawer() {
  const drawer = root.querySelector("[data-role=drawer]");
  if (!drawer) return;
  const device = (graph.devices || []).find((item) => item.id === selectedId);
  if (!device) {
    drawer.hidden = true;
    drawer.innerHTML = "";
    return;
  }
  drawer.hidden = false;
  const fleet = device.fleet || {};
  const ports = (device.ports || []).map((port) => `${port.proto || "tcp"}/${port.port}`).join(", ");
  drawer.innerHTML = `
    <header class="drawer-head">
      <h3>${esc(device.name)}</h3>
      <button class="btn btn-quiet" type="button" data-action="close-drawer">Close</button>
    </header>
    <p class="topo-status-line"><span class="status-dot" data-role="drawer-dot" style="background:${statusColor(device.status)}"></span>
      <span data-role="drawer-status">${esc(device.status || "unknown")}</span>
      <span data-role="drawer-latency">${esc(latencyText(device))}</span></p>
    <p class="panel-sub" data-role="drawer-alert">${esc(device.alert || "No active alert")}</p>
    ${device.fleet ? `<p class="panel-sub">Fleet CPU ${esc(num(fleet.cpu_pct))}% · RAM ${esc(num(fleet.ram_pct))}% · ${esc(fleet.gpu_count || 0)} GPU · ${esc(num(fleet.temp_c))} °C</p>` : ""}
    <p class="panel-sub">Probe ${esc((device.probe && device.probe.detail) || "no probe yet")}</p>
    ${overlayText(device)}
    <label class="field-label">Name <input class="input" data-field="name" value="${esc(device.name || "")}"></label>
    <p class="panel-sub">Name source ${esc(device.name_source || "manual")}</p>
    <dl class="topo-facts">
      <div><dt>IP</dt><dd>${esc(device.ip || "—")}</dd></div>
      <div><dt>MAC</dt><dd>${esc(device.mac || "—")}</dd></div>
      <div><dt>Host</dt><dd>${esc(device.hostname || "—")}</dd></div>
      <div><dt>Ports</dt><dd>${esc(ports || "—")}</dd></div>
    </dl>
    <label class="field-label">VLAN <input class="input" data-field="vlan" value="${esc(device.vlan || "")}"></label>
    <label class="field-label">Site <input class="input" data-field="site" value="${esc(device.site || "")}"></label>
    <label class="field-label">Subnet <input class="input" data-field="subnet" value="${esc(device.subnet || "")}"></label>
    <label class="field-label">Connection
      <select class="select" data-field="connection">
        ${["lan", "tailscale", "vpn", "virtual"].map((value) => `<option value="${value}"${device.connection === value ? " selected" : ""}>${value}</option>`).join("")}
      </select>
    </label>
    <label class="field-label">Preset
      <select class="select" data-role="preset-pick">
        <option value="">Choose a preset</option>
        ${presets.map((preset) => `<option value="${esc(preset.id)}">${esc(preset.name)}</option>`).join("")}
      </select>
    </label>
    <div class="topo-actions">
      <button class="btn btn-quiet" type="button" data-action="apply-preset">Apply preset</button>
      <button class="btn btn-quiet" type="button" data-action="save-preset">Save as preset</button>
    </div>
    <label class="field-label">AI dependency
      <select class="select" data-role="link-target">
        <option value="">Link to…</option>
        ${(graph.devices || []).filter((item) => item.id !== device.id).map((item) => `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join("")}
      </select>
    </label>
    <button class="btn btn-quiet" type="button" data-action="link-ai">Draw AI link</button>
    <div class="topo-actions">
      <button class="btn" type="button" data-action="save-meta">Save details</button>
      <button class="btn btn-quiet" type="button" data-action="reset-name">Reset to auto-name</button>
      <button class="btn btn-quiet" type="button" data-action="toggle-lock">${device.locked ? "Unlock" : "Lock"}</button>
      ${device.fleet_node_id ? `<button class="btn btn-quiet" type="button" data-action="open-node">Fleet detail</button>` : ""}
      <button class="btn btn-quiet" type="button" data-action="hide-device">Hide</button>
    </div>
    <h3>Docs</h3>
    <pre class="doc-auto" data-role="auto-doc"></pre>
    <label class="field-label">Notes</label>
    <textarea class="input topo-notes" data-role="manual-doc" rows="6" spellcheck="false"></textarea>
    <div class="topo-actions">
      <button class="btn btn-primary" type="button" data-action="save-doc">Save notes</button>
      <button class="btn btn-quiet" type="button" data-action="export-doc">Export Markdown</button>
    </div>`;
  drawer.querySelector('[data-action="close-drawer"]').addEventListener("click", () => {
    selectedId = null;
    paint();
  });
  drawer.querySelector('[data-action="save-meta"]').addEventListener("click", saveMeta);
  drawer.querySelector('[data-action="reset-name"]').addEventListener("click", () => resetName(device.id));
  drawer.querySelector('[data-action="apply-preset"]').addEventListener("click", () => applyPreset(device.id));
  drawer.querySelector('[data-action="save-preset"]').addEventListener("click", () => savePreset(device.id));
  drawer.querySelector('[data-action="link-ai"]').addEventListener("click", () => linkAi(device.id));
  drawer.querySelector('[data-action="toggle-lock"]').addEventListener("click", () => toggleLock(device.id));
  const openNode = drawer.querySelector('[data-action="open-node"]');
  if (openNode && ctxRef) openNode.addEventListener("click", () => ctxRef.navigate("node", device.fleet_node_id));
  drawer.querySelector('[data-action="hide-device"]').addEventListener("click", () => hideDevice(device.id));
  drawer.querySelector('[data-action="save-doc"]').addEventListener("click", saveDoc);
  drawer.querySelector('[data-action="export-doc"]').addEventListener("click", exportDoc);
  loadDrawerDoc(device.id);
}

function patchLiveStatus() {
  if (!root) return;
  (graph.devices || []).forEach((device) => {
    const dot = root.querySelector(`[data-device="${cssEscape(device.id)}"] .topo-status`);
    if (dot) dot.setAttribute("fill", statusColor(device.status));
  });
  patchDrawerStatus();
}

function patchDrawerStatus() {
  const device = (graph.devices || []).find((item) => item.id === selectedId);
  const drawer = root && root.querySelector("[data-role=drawer]");
  if (!device || !drawer) return;
  const status = drawer.querySelector("[data-role=drawer-status]");
  const latency = drawer.querySelector("[data-role=drawer-latency]");
  const alert = drawer.querySelector("[data-role=drawer-alert]");
  const dot = drawer.querySelector("[data-role=drawer-dot]");
  if (status) status.textContent = device.status || "unknown";
  if (latency) latency.textContent = latencyText(device);
  if (alert) alert.textContent = device.alert || "No active alert";
  if (dot) dot.style.background = statusColor(device.status);
}

async function loadDrawerDoc(deviceId) {
  try {
    const payload = await apiGet(`/api/v2/topology/devices/${encodeURIComponent(deviceId)}/doc`);
    if (!root || selectedId !== deviceId) return;
    const auto = root.querySelector("[data-role=auto-doc]");
    const manual = root.querySelector("[data-role=manual-doc]");
    if (auto) auto.textContent = payload.auto || "";
    if (manual && document.activeElement !== manual) manual.value = payload.manual || "";
  } catch (err) {
    const auto = root && root.querySelector("[data-role=auto-doc]");
    if (auto) auto.textContent = err.message || "Docs unavailable";
  }
}

async function saveMeta() {
  const device = (graph.devices || []).find((item) => item.id === selectedId);
  if (!device || !root) return;
  const body = {};
  root.querySelectorAll("[data-field]").forEach((field) => {
    body[field.dataset.field] = field.value;
  });
  if (body.name === device.name) delete body.name;
  try {
    await apiPut(`/api/v2/topology/devices/${encodeURIComponent(device.id)}`, body);
    await refresh();
  } catch (err) {
    note(err.message || "Could not save details");
  }
}

async function saveDoc() {
  if (!selectedId || !root) return;
  const manual = root.querySelector("[data-role=manual-doc]");
  try {
    await apiPut(`/api/v2/topology/devices/${encodeURIComponent(selectedId)}/doc`, {
      manual: manual ? manual.value : "",
    });
    note("Notes saved");
  } catch (err) {
    note(err.message || "Could not save notes");
  }
}

async function exportDoc() {
  if (!selectedId) return;
  const payload = await apiGet(`/api/v2/topology/devices/${encodeURIComponent(selectedId)}/doc`);
  const blob = new Blob([payload.markdown || ""], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = safeDownload(payload.filename);
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function hideDevice(deviceId) {
  try {
    await apiPut(`/api/v2/topology/devices/${encodeURIComponent(deviceId)}`, { hidden: true });
    selectedId = null;
    await refresh();
  } catch (err) {
    note(err.message || "Could not hide that device");
  }
}

async function toggleLock(deviceId) {
  const device = (graph.devices || []).find((item) => item.id === deviceId);
  if (!device) return;
  const at = place(device, 0);
  // The drawer is left in place while it holds focus, so a click on Lock would
  // otherwise keep the old label. Move focus out before the redraw.
  const drawer = root && root.querySelector("[data-role=drawer]");
  if (drawer && drawer.contains(document.activeElement) && document.activeElement.blur) {
    document.activeElement.blur();
  }
  try {
    await apiPost(`/api/v2/topology/devices/${encodeURIComponent(deviceId)}/position`, {
      x: at.x, y: at.y, locked: !device.locked,
    });
    await refresh();
  } catch (err) {
    note(err.message || "Could not lock that node");
  }
}

function onPointerDown(event) {
  const lock = event.target.closest("[data-lock]");
  if (lock) {
    event.preventDefault();
    event.stopPropagation();
    toggleLock(lock.dataset.lock);
    return;
  }
  const node = event.target.closest("[data-device]");
  const svg = root.querySelector("[data-role=svg]");
  if (node) {
    const device = (graph.devices || []).find((item) => item.id === node.dataset.device);
    if (!device) return;
    const at = place(device, visibleDevices().findIndex((item) => item.id === device.id));
    pointer = {
      kind: device.locked ? "select" : "drag",
      id: device.id,
      cx: event.clientX,
      cy: event.clientY,
      ox: at.x,
      oy: at.y,
      moved: false,
    };
    svg.setPointerCapture(event.pointerId);
    return;
  }
  pointer = { kind: "pan", cx: event.clientX, cy: event.clientY, ox: view.x, oy: view.y, moved: false };
  svg.setPointerCapture(event.pointerId);
}

function onPointerMove(event) {
  if (!pointer || !root) return;
  if (pointer.kind === "pan") {
    view.x = pointer.ox + (event.clientX - pointer.cx);
    view.y = pointer.oy + (event.clientY - pointer.cy);
    pointer.moved = true;
    applyTransform();
    return;
  }
  if (pointer.kind !== "drag") return;
  const device = (graph.devices || []).find((item) => item.id === pointer.id);
  if (!device) return;
  const dx = (event.clientX - pointer.cx) / view.k;
  const dy = (event.clientY - pointer.cy) / view.k;
  if (Math.abs(dx) + Math.abs(dy) > 3) pointer.moved = true;
  device.x = pointer.ox + dx;
  device.y = pointer.oy + dy;
  const node = root.querySelector(`[data-device="${cssEscape(device.id)}"]`);
  if (node) node.setAttribute("transform", `translate(${device.x} ${device.y})`);
  moveLinks(device.id);
}

function onPointerUp() {
  if (!pointer) return;
  const action = pointer;
  pointer = null;
  if (action.kind === "select" || (action.kind === "drag" && !action.moved)) {
    selectedId = action.id;
    paint();
    return;
  }
  if (action.kind === "drag" && action.moved) {
    const device = (graph.devices || []).find((item) => item.id === action.id);
    if (!device) return;
    apiPost(`/api/v2/topology/devices/${encodeURIComponent(device.id)}/position`, {
      x: device.x, y: device.y, locked: Boolean(device.locked),
    }).catch((err) => note(err.message || "Could not save the position"));
  }
}

function onWheel(event) {
  event.preventDefault();
  const svg = root.querySelector("[data-role=svg]");
  const rect = svg.getBoundingClientRect();
  const px = event.clientX - rect.left;
  const py = event.clientY - rect.top;
  const worldX = (px - view.x) / view.k;
  const worldY = (py - view.y) / view.k;
  const next = Math.min(2.6, Math.max(0.35, view.k * (event.deltaY < 0 ? 1.08 : 0.92)));
  view.k = next;
  view.x = px - worldX * view.k;
  view.y = py - worldY * view.k;
  applyTransform();
}

function zoomBy(factor) {
  const svg = root.querySelector("[data-role=svg]");
  const rect = svg.getBoundingClientRect();
  onWheel({
    preventDefault() {},
    clientX: rect.left + rect.width / 2,
    clientY: rect.top + rect.height / 2,
    deltaY: factor > 1 ? -1 : 1,
  });
}

function applyTransform() {
  const world = root && root.querySelector("[data-role=world]");
  if (world) world.setAttribute("transform", `translate(${view.x} ${view.y}) scale(${view.k})`);
}

function moveLinks(deviceId) {
  const devices = visibleDevices();
  const index = new Map(devices.map((device, i) => [device.id, i]));
  root.querySelectorAll(`[data-src="${cssEscape(deviceId)}"], [data-dst="${cssEscape(deviceId)}"]`).forEach((line) => {
    const a = center(devices, index, line.dataset.src);
    const b = center(devices, index, line.dataset.dst);
    line.setAttribute("x1", a.x);
    line.setAttribute("y1", a.y);
    line.setAttribute("x2", b.x);
    line.setAttribute("y2", b.y);
  });
}

function place(device, index) {
  if (typeof device.x === "number" && typeof device.y === "number") return { x: device.x, y: device.y };
  return { x: 48 + (index % 5) * 200, y: 48 + Math.floor(index / 5) * 140 };
}

function center(devices, index, id) {
  const device = devices.find((item) => item.id === id);
  const at = device ? place(device, index.get(id) || 0) : { x: 0, y: 0 };
  return { x: at.x + NODE_W / 2, y: at.y + NODE_H / 2 };
}

function statusColor(status) {
  if (status === "online") return "var(--state-ok)";
  if (status === "degraded") return "var(--state-warn)";
  if (status === "offline") return "var(--state-crit)";
  return "var(--state-offline)";
}

function linkColor(kind) {
  return linkStyle(kind).color;
}

function linkStyle(kind) {
  if (kind === "ts-direct" || kind === "tailscale") return { color: "var(--state-ok)", dash: "none" };
  if (kind === "ts-peer-relay") return { color: "var(--accent-primary)", dash: "7 4" };
  if (kind === "ts-derp") return { color: "var(--state-warn)", dash: "1 4" };
  if (kind === "ai") return { color: "var(--state-warn)", dash: "2 3" };
  if (kind === "vpn") return { color: "var(--state-warn)", dash: "none" };
  if (kind === "virtual") return { color: "var(--text-muted)", dash: "4 3" };
  return { color: "var(--accent-primary)", dash: "none" };
}

function linkVisible(link) {
  if (link.kind === "ts-direct" || link.kind === "ts-peer-relay" || link.kind === "ts-derp" || link.kind === "tailscale") {
    return layers.tailscale !== false;
  }
  if (link.kind === "ai") return layers.ai !== false;
  if (link.kind === "virtual") return layers.hypervisor !== false;
  return layers.physical !== false;
}

function aiBadge(device) {
  const ai = device.meta && device.meta.ai;
  if (!ai) return device.meta && device.meta.badge ? device.meta.badge : "";
  const bits = [];
  if (ai.lmstudio && ai.lmstudio.ok) bits.push("LM");
  if (ai.ollama && ai.ollama.ok) bits.push("Ol");
  if (ai.comfyui && ai.comfyui.ok) bits.push("Cf");
  if ((ai.custom || []).some((row) => row && row.ok)) bits.push("MCP");
  if (!bits.length && device.meta.badge) return device.meta.badge;
  return bits.join(" ");
}

function overlayText(device) {
  const lines = [];
  const tailscale = device.meta && device.meta.tailscale;
  if (tailscale) {
    const roles = (tailscale.roles || []).join(", ");
    lines.push(`Tailscale ${tailscale.ip || "—"} · ${tailscale.state || "unknown"} · ${tailscale.edge || "no edge"}${roles ? ` · ${roles}` : ""}`);
  }
  const ai = device.meta && device.meta.ai;
  if (ai) {
    ["lmstudio", "ollama", "comfyui"].forEach((name) => {
      const block = ai[name];
      if (!block) return;
      const models = (block.models || []).slice(0, 3).join(", ");
      lines.push(`${name} ${block.ok ? "up" : "down"}${models ? ` · ${models}` : ""}`);
    });
  }
  if (!lines.length) return "";
  return `<p class="panel-sub">${esc(lines.join(" · "))}</p>`;
}

async function loadLayouts() {
  try {
    const payload = await apiGet("/api/v2/topology/arrangements");
    layouts = (payload && payload.arrangements) || [];
  } catch (_err) {
    layouts = [];
  }
  const select = root && root.querySelector("[data-role=layout]");
  if (!select) return;
  const current = select.value;
  select.innerHTML = layouts.map((item) => (
    `<option value="${esc(item.id)}">${esc(item.name || item.id)}</option>`
  )).join("");
  if ([...select.options].some((option) => option.value === current)) select.value = current;
}

async function applyLayout() {
  const select = root && root.querySelector("[data-role=layout]");
  const forceBox = root && root.querySelector("[data-role=layout-force]");
  const id = select ? select.value : "";
  if (!id) return;
  try {
    const result = await apiPost("/api/v2/topology/arrangements/apply", {
      id,
      force: Boolean(forceBox && forceBox.checked),
    });
    if (result.layers) {
      Object.keys(layers).forEach((key) => {
        if (key in result.layers) layers[key] = Boolean(result.layers[key]);
      });
      root.querySelectorAll("[data-layer]").forEach((input) => {
        input.checked = layers[input.dataset.layer] !== false;
      });
    }
    if (result.view) {
      view.x = Number(result.view.x);
      view.y = Number(result.view.y);
      view.k = Number(result.view.k) || view.k;
    }
    animateTo(result.positions || {});
    note(result.skipped ? `Layout applied, ${result.skipped} locked` : "Layout applied");
  } catch (err) {
    note(err.message || "Could not apply that layout");
  }
}

async function saveLayout() {
  const name = window.prompt("Layout name", "My layout");
  if (!name) return;
  try {
    await apiPost("/api/v2/topology/arrangements", { name, layers, view });
    note("Layout saved");
    await loadLayouts();
  } catch (err) {
    note(err.message || "Could not save that layout");
  }
}

async function rerunNames() {
  try {
    const result = await apiPost("/api/v2/topology/naming/rerun", {});
    note(`Auto-named ${result.renamed || 0} unlocked devices`);
    await refresh();
  } catch (err) {
    note(err.message || "Could not re-run auto-naming");
  }
}

async function resetName(deviceId) {
  try {
    await apiPost(`/api/v2/topology/devices/${encodeURIComponent(deviceId)}/reset-name`, {});
    note("Name reset");
    await refresh();
  } catch (err) {
    note(err.message || "Could not reset that name");
  }
}

function animateTo(positions) {
  const ids = Object.keys(positions || {});
  if (!ids.length || !root) return;
  const from = {};
  ids.forEach((id) => {
    const device = (graph.devices || []).find((item) => item.id === id);
    if (!device) return;
    const at = place(device, 0);
    from[id] = { x: at.x, y: at.y };
    device.x = at.x;
    device.y = at.y;
  });
  arranging = true;
  const started = performance.now();
  const step = (now) => {
    if (!root) {
      arranging = false;
      return;
    }
    const t = Math.min(1, (now - started) / 300);
    const ease = t * (2 - t);
    ids.forEach((id) => {
      const device = (graph.devices || []).find((item) => item.id === id);
      const origin = from[id];
      const target = positions[id];
      if (!device || !origin || !target) return;
      device.x = origin.x + (Number(target.x) - origin.x) * ease;
      device.y = origin.y + (Number(target.y) - origin.y) * ease;
    });
    paintCanvas();
    if (t < 1) requestAnimationFrame(step);
    else arranging = false;
  };
  requestAnimationFrame(step);
}

async function loadPresets() {
  try {
    const payload = await apiGet("/api/v2/topology/presets");
    presets = (payload && payload.presets) || [];
    if (selectedId) paint();
  } catch (_err) {
    presets = [];
  }
}

async function applyPreset(deviceId) {
  const select = root && root.querySelector("[data-role=preset-pick]");
  const presetId = select ? select.value : "";
  if (!presetId) {
    note("Choose a preset first");
    return;
  }
  try {
    await apiPost(`/api/v2/topology/devices/${encodeURIComponent(deviceId)}/apply-preset`, { preset_id: presetId });
    note("Preset applied");
    await refresh();
  } catch (err) {
    note(err.message || "Could not apply that preset");
  }
}

async function savePreset(deviceId) {
  const device = (graph.devices || []).find((item) => item.id === deviceId);
  const name = window.prompt("Preset name", device ? `${device.name} preset` : "Custom preset");
  if (!name) return;
  try {
    await apiPost(`/api/v2/topology/devices/${encodeURIComponent(deviceId)}/save-preset`, { name });
    note("Preset saved");
    await loadPresets();
  } catch (err) {
    note(err.message || "Could not save that preset");
  }
}

async function linkAi(deviceId) {
  const select = root && root.querySelector("[data-role=link-target]");
  const dst = select ? select.value : "";
  if (!dst) {
    note("Choose a device to link");
    return;
  }
  try {
    await apiPost("/api/v2/topology/links", { src_id: deviceId, dst_id: dst, kind: "ai", label: "depends" });
    note("AI link saved");
    await refresh();
  } catch (err) {
    note(err.message || "Could not draw that link");
  }
}

function latencyText(device) {
  return typeof device.latency_ms === "number" ? `${Math.round(device.latency_ms)} ms` : "no latency";
}

function num(value) {
  return typeof value === "number" && Number.isFinite(value) ? Math.round(value) : "—";
}

function trim(value, length) {
  const text = String(value || "");
  return text.length > length ? `${text.slice(0, length - 1)}…` : text;
}

function note(message) {
  const host = root && root.querySelector("[data-role=scan-note]");
  if (host) host.textContent = message || "";
}

function safeDownload(name) {
  const cleaned = String(name || "device.md").replace(/[^A-Za-z0-9._-]+/g, "-").replace(/-+/g, "-").replace(/^-+|-+$/g, "");
  if (!cleaned) return "device.md";
  return cleaned.endsWith(".md") ? cleaned : `${cleaned}.md`;
}

function cssEscape(value) {
  if (window.CSS && CSS.escape) return CSS.escape(value);
  return String(value).replace(/"/g, "");
}
