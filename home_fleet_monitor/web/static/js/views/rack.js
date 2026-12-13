/* Rack elevation — U slots, faceplates and port-to-port patch cables. */

import { esc } from "../state.js";
import { apiDelete, apiGet, apiPost } from "../api.js";

const U_PX = 28;

let root = null;
let ctxRef = null;
let payload = { racks: [], faceplates: {} };
let devices = [];
let rackId = null;
let face = "front";
let focusDevice = null;

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  focusDevice = ctx.param || null;
  el.innerHTML = `
    <header class="view-head">
      <div>
        <h2>Rack</h2>
        <p class="view-sub">Mount gear on the U grid and patch a port to a port. Front and rear are separate faces.</p>
      </div>
      <div class="topo-actions">
        <button class="btn btn-quiet" type="button" data-face="front">Front</button>
        <button class="btn btn-quiet" type="button" data-face="rear">Rear</button>
        <button class="btn btn-quiet" type="button" data-action="import-links">Import links</button>
      </div>
    </header>
    <p class="panel-sub" data-role="note"></p>
    <div class="rack-layout">
      <aside class="panel topo-side">
        <h3>Racks</h3>
        <div data-role="rack-list"></div>
        <h3>New rack</h3>
        <input class="input" data-role="rack-name" placeholder="Name" autocomplete="off">
        <input class="input" data-role="rack-units" type="number" min="4" max="58" value="42">
        <select class="select" data-role="rack-numbering">
          <option value="bottom-up">U1 at the bottom</option>
          <option value="top-down">U1 at the top</option>
        </select>
        <button class="btn" type="button" data-action="add-rack">Add rack</button>
        <h3>Mount</h3>
        <select class="select" data-role="mount-device"></select>
        <select class="select" data-role="mount-plate"></select>
        <input class="input" data-role="mount-u" type="number" min="1" value="1" placeholder="U start">
        <button class="btn" type="button" data-action="add-mount">Place in rack</button>
        <h3>Patch</h3>
        <select class="select" data-role="cable-a"></select>
        <select class="select" data-role="cable-b"></select>
        <select class="select" data-role="cable-kind">
          <option value="copper">Copper</option>
          <option value="fiber">Fiber</option>
          <option value="dac">DAC</option>
          <option value="power">Power</option>
        </select>
        <input class="input" data-role="cable-vlan" placeholder="VLAN" autocomplete="off">
        <button class="btn" type="button" data-action="add-cable">Draw cable</button>
        <div data-role="cable-list"></div>
      </aside>
      <div class="rack-stage" data-role="stage"></div>
    </div>`;
  el.querySelector('[data-action="add-rack"]').addEventListener("click", addRack);
  el.querySelector('[data-action="add-mount"]').addEventListener("click", addMount);
  el.querySelector('[data-action="add-cable"]').addEventListener("click", addCable);
  el.querySelector('[data-action="import-links"]').addEventListener("click", importLinks);
  el.querySelectorAll("[data-face]").forEach((button) => {
    button.addEventListener("click", () => {
      face = button.dataset.face;
      paint();
    });
  });
  refresh();
}

export function update() {}

export function onRoute(_el, param) {
  focusDevice = param || null;
  paint();
}

export function destroy() {
  root = null;
  ctxRef = null;
}

async function refresh() {
  if (!root) return;
  try {
    const [racks, graph] = await Promise.all([
      apiGet("/api/v2/topology/racks"),
      apiGet("/api/v2/topology/graph"),
    ]);
    if (!root) return;
    payload = racks || payload;
    devices = (graph && graph.devices) || [];
    if (!rackId && payload.racks && payload.racks[0]) rackId = payload.racks[0].id;
    if (focusDevice) {
      const owner = (payload.racks || []).find((rack) =>
        (rack.mounts || []).some((mount) => mount.device_id === focusDevice)
      );
      if (owner) rackId = owner.id;
    }
    paint();
  } catch (err) {
    note(err && err.status === 503 ? "Rack view is off in agent mode." : (err.message || "Rack view unavailable"));
  }
}

function currentRack() {
  return (payload.racks || []).find((rack) => rack.id === rackId) || null;
}

function paint() {
  if (!root) return;
  paintRackList();
  paintForms();
  paintElevation();
  paintCables();
  root.querySelectorAll("[data-face]").forEach((button) => {
    button.classList.toggle("active", button.dataset.face === face);
  });
}

function paintRackList() {
  const host = root.querySelector("[data-role=rack-list]");
  if (!host) return;
  const racks = payload.racks || [];
  if (!racks.length) {
    host.innerHTML = '<p class="empty-state">No racks yet.</p>';
    return;
  }
  host.innerHTML = racks.map((rack) => `
    <button type="button" class="btn btn-quiet rack-pick${rack.id === rackId ? " active" : ""}" data-rack="${esc(rack.id)}">
      ${esc(rack.name)} · ${esc(rack.units)}U
    </button>`).join("");
  host.querySelectorAll("[data-rack]").forEach((button) => {
    button.addEventListener("click", () => {
      rackId = button.dataset.rack;
      paint();
    });
  });
}

function paintForms() {
  const deviceSelect = root.querySelector("[data-role=mount-device]");
  const plateSelect = root.querySelector("[data-role=mount-plate]");
  if (deviceSelect) {
    const current = deviceSelect.value;
    deviceSelect.innerHTML = devices.map((device) =>
      `<option value="${esc(device.id)}">${esc(device.name)}</option>`
    ).join("");
    if (current) deviceSelect.value = current;
  }
  if (plateSelect) {
    const plates = Object.keys(payload.faceplates || {});
    const current = plateSelect.value;
    plateSelect.innerHTML = plates.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("");
    if (current) plateSelect.value = current;
  }
  const rack = currentRack();
  const mounts = ((rack && rack.mounts) || []).filter((mount) => mount.face === face);
  const options = [];
  mounts.forEach((mount) => {
    (mount.ports || []).forEach((port) => {
      options.push({ value: `${mount.id}|${port}`, label: `${mount.device_name || mount.label || "gear"} ${port}` });
    });
  });
  ["cable-a", "cable-b"].forEach((role) => {
    const select = root.querySelector(`[data-role=${role}]`);
    if (!select) return;
    const current = select.value;
    select.innerHTML = options.map((option) =>
      `<option value="${esc(option.value)}">${esc(option.label)}</option>`
    ).join("");
    if (current) select.value = current;
  });
  const list = root.querySelector("[data-role=cable-list]");
  if (list && rack) {
    const cables = rack.cables || [];
    list.innerHTML = cables.length
      ? cables.map((cable) => `
        <div class="cable-row">
          <span class="cable-swatch" style="background:${esc(cable.color || "#6cb4ee")}"></span>
          <span>${esc(cable.kind)} ${esc(cable.a_port)}–${esc(cable.b_port)}${cable.vlan ? ` vlan ${esc(cable.vlan)}` : ""}</span>
          <button class="btn btn-quiet" type="button" data-unplug="${esc(cable.id)}">Unplug</button>
        </div>`).join("")
      : '<p class="empty-state">No patch cables yet.</p>';
    list.querySelectorAll("[data-unplug]").forEach((button) => {
      button.addEventListener("click", () => unplug(button.dataset.unplug));
    });
  }
}

function paintElevation() {
  const stage = root.querySelector("[data-role=stage]");
  if (!stage) return;
  const rack = currentRack();
  if (!rack) {
    stage.innerHTML = '<p class="empty-state">Add a rack to start the elevation.</p>';
    return;
  }
  const units = Number(rack.units) || 42;
  const mounts = (rack.mounts || []).filter((mount) => mount.face === face);
  const rows = [];
  for (let u = units; u >= 1; u -= 1) {
    const label = rack.numbering === "top-down" ? units - u + 1 : u;
    rows.push(`<div class="rack-u"><span>${label}</span></div>`);
  }
  const blocks = mounts.map((mount) => {
    const top = rack.numbering === "top-down"
      ? (Number(mount.u_start) - 1) * U_PX
      : (units - (Number(mount.u_start) + Number(mount.u_height) - 1)) * U_PX;
    const height = Number(mount.u_height) * U_PX - 2;
    const left = (Number(mount.col) / 12) * 100;
    const width = (Number(mount.col_span) / 12) * 100;
    const ports = (mount.ports || []).map((port) =>
      `<button type="button" class="rack-port" data-port-key="${esc(mount.id)}:${esc(port)}">${esc(port)}</button>`
    ).join("");
    return `
      <article class="rack-mount status-${esc(mount.status || "unknown")}" data-mount="${esc(mount.id)}"
               style="top:${top}px;height:${height}px;left:${left}%;width:${width}%">
        <header>
          <strong>${esc(mount.device_name || mount.label || mount.faceplate)}</strong>
          <button class="btn btn-quiet" type="button" data-unmount="${esc(mount.id)}">Unmount</button>
        </header>
        <p>${esc(mount.faceplate)} · U${esc(mount.u_start)}</p>
        <div class="rack-ports">${ports}</div>
      </article>`;
  }).join("");
  stage.innerHTML = `
    <div class="rack-frame" style="height:${units * U_PX}px">
      <div class="rack-units">${rows.join("")}</div>
      <div class="rack-bay">${blocks}</div>
      <svg class="rack-cables" data-role="cables"></svg>
    </div>`;
  stage.querySelectorAll("[data-unmount]").forEach((button) => {
    button.addEventListener("click", () => unmount(button.dataset.unmount));
  });
  stage.querySelectorAll("[data-port-key]").forEach((button) => {
    button.addEventListener("click", () => pickPort(button.dataset.portKey));
  });
  requestAnimationFrame(drawCables);
}

function paintCables() {
  requestAnimationFrame(drawCables);
}

function drawCables() {
  if (!root) return;
  const frame = root.querySelector(".rack-frame");
  const svg = root.querySelector("[data-role=cables]");
  const rack = currentRack();
  if (!frame || !svg || !rack) return;
  const box = frame.getBoundingClientRect();
  const shown = new Set(((rack.mounts || []).filter((mount) => mount.face === face)).map((mount) => mount.id));
  const lines = (rack.cables || []).map((cable) => {
    if (!shown.has(cable.a_mount_id) || !shown.has(cable.b_mount_id)) return "";
    const a = portPoint(frame, `${cable.a_mount_id}:${cable.a_port}`, box);
    const b = portPoint(frame, `${cable.b_mount_id}:${cable.b_port}`, box);
    if (!a || !b) return "";
    const mid = (a.y + b.y) / 2;
    return `<path d="M ${a.x} ${a.y} C ${a.x} ${mid}, ${b.x} ${mid}, ${b.x} ${b.y}" fill="none" stroke="${esc(cable.color || "#6cb4ee")}" stroke-width="2"></path>`;
  }).join("");
  svg.setAttribute("viewBox", `0 0 ${box.width} ${box.height}`);
  svg.innerHTML = lines;
}

function portPoint(frame, key, box) {
  const button = frame.querySelector(`[data-port-key="${cssEscape(key)}"]`);
  if (!button) return null;
  const rect = button.getBoundingClientRect();
  return {
    x: rect.left + rect.width / 2 - box.left,
    y: rect.top + rect.height / 2 - box.top,
  };
}

function pickPort(key) {
  const [mountId, port] = String(key).split(":");
  const first = root.querySelector("[data-role=cable-a]");
  const second = root.querySelector("[data-role=cable-b]");
  if (!first || !second) return;
  const value = `${mountId}|${port}`;
  if (!first.value || first.value === value) first.value = value;
  else second.value = value;
}

async function addRack() {
  const name = root.querySelector("[data-role=rack-name]");
  const units = root.querySelector("[data-role=rack-units]");
  const numbering = root.querySelector("[data-role=rack-numbering]");
  try {
    const payload = await apiPost("/api/v2/topology/racks", {
      name: name.value.trim() || "Rack",
      units: Number(units.value) || 42,
      numbering: numbering.value,
    });
    rackId = payload.rack && payload.rack.id;
    name.value = "";
    await refresh();
  } catch (err) {
    note(err.message || "Could not add the rack");
  }
}

async function addMount() {
  if (!rackId) return note("Add a rack first");
  const device = root.querySelector("[data-role=mount-device]");
  const plate = root.querySelector("[data-role=mount-plate]");
  const uStart = root.querySelector("[data-role=mount-u]");
  try {
    await apiPost(`/api/v2/topology/racks/${encodeURIComponent(rackId)}/mounts`, {
      device_id: device.value,
      faceplate: plate.value,
      face,
      u_start: Number(uStart.value) || 1,
    });
    await refresh();
  } catch (err) {
    note(err.message || "That slot is not free");
  }
}

async function addCable() {
  const a = root.querySelector("[data-role=cable-a]");
  const b = root.querySelector("[data-role=cable-b]");
  const kind = root.querySelector("[data-role=cable-kind]");
  const vlan = root.querySelector("[data-role=cable-vlan]");
  if (!a.value || !b.value) return note("Pick two ports");
  const [aMount, aPort] = a.value.split("|");
  const [bMount, bPort] = b.value.split("|");
  try {
    await apiPost("/api/v2/topology/cables", {
      a_mount_id: aMount, a_port: aPort, b_mount_id: bMount, b_port: bPort,
      kind: kind.value, vlan: vlan.value.trim(),
    });
    vlan.value = "";
    await refresh();
  } catch (err) {
    note(err.message || "Could not patch those ports");
  }
}

async function importLinks() {
  try {
    const result = await apiPost("/api/v2/topology/racks/import-links", {});
    note(result.added ? `Drew ${result.added} cable${result.added === 1 ? "" : "s"} from topology links` : "No new cables to import");
    await refresh();
  } catch (err) {
    note(err.message || "Could not import links");
  }
}

async function unmount(mountId) {
  try {
    await apiDelete(`/api/v2/topology/mounts/${encodeURIComponent(mountId)}`);
    await refresh();
  } catch (err) {
    note(err.message || "Could not unmount");
  }
}

async function unplug(cableId) {
  try {
    await apiDelete(`/api/v2/topology/cables/${encodeURIComponent(cableId)}`);
    await refresh();
  } catch (err) {
    note(err.message || "Could not unplug");
  }
}

function note(message) {
  const host = root && root.querySelector("[data-role=note]");
  if (host) host.textContent = message || "";
}

function cssEscape(value) {
  if (window.CSS && CSS.escape) return CSS.escape(value);
  return String(value).replace(/"/g, "");
}

void ctxRef;
