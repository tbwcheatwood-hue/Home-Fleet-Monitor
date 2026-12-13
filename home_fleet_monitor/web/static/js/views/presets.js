/* Presets — built-in node templates plus custom ones saved from the map. */

import { esc } from "../state.js";
import { apiDelete, apiGet, apiPost } from "../api.js";

let root = null;
let ctxRef = null;
let presets = [];
let devices = [];

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  el.innerHTML = `
    <header class="view-head">
      <div>
        <h2>Presets</h2>
        <p class="view-sub">Start a node from a template, or apply one without replacing notes and live metrics.</p>
      </div>
    </header>
    <p class="panel-sub" data-role="note"></p>
    <div class="preset-layout">
      <section class="panel">
        <h3>New node</h3>
        <label class="field-label">Preset <select class="select" data-role="create-preset"></select></label>
        <label class="field-label">Name <input class="input" data-role="create-name" autocomplete="off"></label>
        <label class="field-label">IP address <input class="input" data-role="create-ip" autocomplete="off"></label>
        <label class="field-label">Hostname <input class="input" data-role="create-host" autocomplete="off"></label>
        <button class="btn" type="button" data-action="create">New node from preset</button>
      </section>
      <section class="panel">
        <h3>Apply to an existing node</h3>
        <label class="field-label">Node <select class="select" data-role="apply-device"></select></label>
        <label class="field-label">Preset <select class="select" data-role="apply-preset"></select></label>
        <div class="topo-actions">
          <button class="btn" type="button" data-action="apply">Apply preset</button>
          <button class="btn btn-quiet" type="button" data-action="save">Save node as preset</button>
        </div>
        <label class="field-label">Custom name <input class="input" data-role="save-name" autocomplete="off"></label>
      </section>
      <section class="panel">
        <h3>Import and export</h3>
        <p class="panel-sub">Export writes custom presets. Import adds them and leaves built-ins and nodes alone.</p>
        <textarea class="input topo-notes" data-role="json" rows="8" spellcheck="false"></textarea>
        <div class="topo-actions">
          <button class="btn btn-quiet" type="button" data-action="export">Export JSON</button>
          <button class="btn btn-quiet" type="button" data-action="import">Import JSON</button>
        </div>
      </section>
    </div>
    <section class="panel preset-catalog" data-role="catalog"></section>`;
  el.querySelector('[data-action="create"]').addEventListener("click", createNode);
  el.querySelector('[data-action="apply"]').addEventListener("click", applyPreset);
  el.querySelector('[data-action="save"]').addEventListener("click", savePreset);
  el.querySelector('[data-action="export"]').addEventListener("click", exportJson);
  el.querySelector('[data-action="import"]').addEventListener("click", importJson);
  refresh();
}

export function update() {
  /* Presets do not follow the telemetry tick. */
}

export function destroy() {
  root = null;
  ctxRef = null;
}

async function refresh() {
  if (!root) return;
  try {
    const [presetPayload, graphPayload] = await Promise.all([
      apiGet("/api/v2/topology/presets"),
      apiGet("/api/v2/topology/graph"),
    ]);
    presets = (presetPayload && presetPayload.presets) || [];
    devices = (graphPayload && graphPayload.devices) || [];
  } catch (err) {
    note(err.message || "Presets are unavailable");
    return;
  }
  paint();
}

function paint() {
  if (!root) return;
  fillSelect(root.querySelector("[data-role=create-preset]"), presets, "id", "name");
  fillSelect(root.querySelector("[data-role=apply-preset]"), presets, "id", "name");
  fillSelect(root.querySelector("[data-role=apply-device]"), devices, "id", "name");
  const catalog = root.querySelector("[data-role=catalog]");
  if (!catalog) return;
  catalog.innerHTML = `
    <h3>Catalog</h3>
    <ul class="preset-list">
      ${presets.map((preset) => `
        <li>
          <strong>${esc(preset.badge || "•")} ${esc(preset.name)}</strong>
          <span class="panel-sub">${esc(preset.category || "")} · ${esc(preset.kind || "host")} · ${preset.builtin ? "built-in" : "custom"}</span>
          ${preset.builtin ? "" : `<button class="btn btn-quiet" type="button" data-delete="${esc(preset.id)}">Delete</button>`}
        </li>`).join("")}
    </ul>`;
  catalog.querySelectorAll("[data-delete]").forEach((button) => {
    button.addEventListener("click", () => removePreset(button.dataset.delete));
  });
}

function fillSelect(select, rows, valueKey, labelKey) {
  if (!select) return;
  const current = select.value;
  select.innerHTML = rows.map((row) => (
    `<option value="${esc(row[valueKey])}">${esc(row[labelKey] || row[valueKey])}</option>`
  )).join("");
  if ([...select.options].some((option) => option.value === current)) select.value = current;
}

async function createNode() {
  const preset = valueOf("[data-role=create-preset]");
  const name = valueOf("[data-role=create-name]").trim();
  if (!name) {
    note("Name is required");
    return;
  }
  try {
    const payload = await apiPost("/api/v2/topology/devices/from-preset", {
      preset_id: preset,
      name,
      ip: valueOf("[data-role=create-ip]").trim(),
      hostname: valueOf("[data-role=create-host]").trim(),
    });
    note(`Created ${name}`);
    const device = payload && payload.device;
    if (device && ctxRef) ctxRef.navigate("topology", device.id);
  } catch (err) {
    note(err.message || "Could not create that node");
  }
}

async function applyPreset() {
  const deviceId = valueOf("[data-role=apply-device]");
  const presetId = valueOf("[data-role=apply-preset]");
  if (!deviceId || !presetId) {
    note("Choose a node and a preset");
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

async function savePreset() {
  const deviceId = valueOf("[data-role=apply-device]");
  const name = valueOf("[data-role=save-name]").trim();
  if (!deviceId || !name) {
    note("Choose a node and a custom name");
    return;
  }
  try {
    await apiPost(`/api/v2/topology/devices/${encodeURIComponent(deviceId)}/save-preset`, { name });
    note("Preset saved");
    await refresh();
  } catch (err) {
    note(err.message || "Could not save that preset");
  }
}

async function exportJson() {
  try {
    const payload = await apiGet("/api/v2/topology/presets/export");
    const text = JSON.stringify({ presets: (payload && payload.presets) || [] }, null, 2);
    const box = root && root.querySelector("[data-role=json]");
    if (box) box.value = text;
    const blob = new Blob([text], { type: "application/json" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "presets.json";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    note("Custom presets exported");
  } catch (err) {
    note(err.message || "Could not export presets");
  }
}

async function importJson() {
  const box = root && root.querySelector("[data-role=json]");
  let payload;
  try {
    payload = JSON.parse(box ? box.value : "");
  } catch (_err) {
    note("That text is not JSON");
    return;
  }
  try {
    const result = await apiPost("/api/v2/topology/presets/import", payload);
    note(`Imported ${result.saved || 0}, skipped ${result.skipped || 0}`);
    await refresh();
  } catch (err) {
    note(err.message || "Could not import presets");
  }
}

async function removePreset(presetId) {
  try {
    await apiDelete(`/api/v2/topology/presets/${encodeURIComponent(presetId)}`);
    note("Preset deleted");
    await refresh();
  } catch (err) {
    note(err.message || "Could not delete that preset");
  }
}

function valueOf(selector) {
  const node = root && root.querySelector(selector);
  return node ? node.value : "";
}

function note(message) {
  const host = root && root.querySelector("[data-role=note]");
  if (host) host.textContent = message || "";
}
