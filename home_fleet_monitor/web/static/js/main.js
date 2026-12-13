/* Home Fleet Monitor — cockpit entry point.
 *
 * Owns the view router, the polling loop, the top status bar, keyboard
 * shortcuts and the theme switch. Views live in ./views/*.js.
 */

import {
  state,
  loadPrefs,
  setPref,
  setState,
  summarize,
  patchText,
  fmtMib,
  fmtNum,
  fmtClock,
  pushSpark,
  isNum,
} from "./state.js";
import { apiGet, createPoller } from "./api.js";
import { refreshAllThemes, redrawSparklines } from "./charts.js";
import { initAlerts, evaluate as evaluateAlerts, wireAlertControls } from "./alerts.js";
import * as fleetMatrix from "./views/fleet_matrix.js";
import * as nodeDetail from "./views/node_detail.js";
import * as mccView from "./views/mcc.js";
import * as diagnosticsView from "./views/diagnostics.js";
import * as aiLabView from "./views/ai_lab.js";
import * as topologyView from "./views/topology.js";
import * as rackView from "./views/rack.js";
import * as presetsView from "./views/presets.js";

const CFG = window.MONITOR_CONFIG || {};
const REFRESH_MS = Math.max(500, parseInt(CFG.refreshMs, 10) || 2000);
const SPARK_LEN = Math.max(20, parseInt(CFG.historyLen, 10) || 90);

const VIEW_MODULES = {
  fleet: fleetMatrix,
  node: nodeDetail,
  mcc: mccView,
  diagnostics: diagnosticsView,
  ailab: aiLabView,
  topology: topologyView,
  rack: rackView,
  presets: presetsView,
};

const VIEW_TITLES = {
  fleet: "Fleet Matrix",
  node: "Node Detail",
  mcc: "Model Control",
  diagnostics: "Diagnostics",
  ailab: "AI Lab",
  topology: "Topology",
  rack: "Rack",
  presets: "Presets",
};

let currentView = null;
let currentName = null;
let telemetryPoller = null;
let nodePoller = null;

/* ------------------------------------------------------------------ */
/* boot                                                                */
/* ------------------------------------------------------------------ */

function boot() {
  loadPrefs();
  if (CFG.theme && !state.prefs.theme) state.prefs.theme = CFG.theme;
  applyTheme(state.prefs.theme, { silent: true });

  initAlerts(() => {});
  wireAlertControls();
  wireTopBar();
  wireKeyboard();
  wireVisibility();

  window.addEventListener("hashchange", route);
  route();
  startPolling();

  setInterval(() => {
    const clock = document.getElementById("clock");
    if (clock) patchText(clock, fmtClock());
  }, 1000);
}

/* ------------------------------------------------------------------ */
/* routing                                                             */
/* ------------------------------------------------------------------ */

function parseHash() {
  const raw = (location.hash || "").replace(/^#\/?/, "");
  const parts = raw.split("/").filter(Boolean);
  const name = VIEW_MODULES[parts[0]] ? parts[0] : state.prefs.view || "fleet";
  return { name, param: parts[1] ? decodeURIComponent(parts[1]) : null };
}

export function navigate(name, param) {
  const target = `#/${name}${param ? `/${encodeURIComponent(param)}` : ""}`;
  if (location.hash === target) {
    route();
    return;
  }
  location.hash = target;
}

function route() {
  const { name, param } = parseHash();
  if (currentName !== name) mountView(name, param);
  else if (param !== undefined) passRouteParam(name, param);
  markActiveTab(name);
  setPref("view", name);
  document.title = `${VIEW_TITLES[name] || "Cockpit"} — ${CFG.appVersion || "Home Fleet Monitor"}`;
}

function mountView(name, param) {
  if (currentView && typeof currentView.destroy === "function") {
    try {
      currentView.destroy();
    } catch (err) {
      console.error("view destroy failed", err);
    }
  }
  const root = document.getElementById("view-root");
  if (!root) return;
  root.innerHTML = "";
  const host = document.createElement("section");
  host.className = `view view-${name}`;
  host.dataset.view = name;
  root.appendChild(host);
  currentName = name;
  currentView = VIEW_MODULES[name];
  const ctx = {
    navigate,
    param,
    refresh,
    setParam: (value) => navigate(name, value),
    isVisible: () => document.visibilityState === "visible",
  };
  try {
    currentView.render(host, ctx);
  } catch (err) {
    console.error("view render failed", err);
    host.innerHTML = `<p class="empty-state">This view failed to start: ${err.message}</p>`;
  }
}

function passRouteParam(name, param) {
  const root = document.getElementById("view-root");
  const host = root ? root.querySelector(".view") : null;
  if (!host) return;
  if (currentView && typeof currentView.onRoute === "function") {
    try {
      currentView.onRoute(host, param);
    } catch (err) {
      console.error("route param failed", err);
    }
  }
}

function markActiveTab(name) {
  document.querySelectorAll(".view-tab").forEach((tab) => {
    const active = tab.dataset.view === name;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
  });
}

/* ------------------------------------------------------------------ */
/* polling                                                             */
/* ------------------------------------------------------------------ */

function startPolling() {
  telemetryPoller = createPoller(pollTelemetry, REFRESH_MS);
  nodePoller = createPoller(pollNodes, Math.max(3000, REFRESH_MS * 2));

  if (state.prefs.paused) return;
  telemetryPoller.start();
  nodePoller.start();
}

async function refresh() {
  if (telemetryPoller) await telemetryPoller.once();
  if (nodePoller) await nodePoller.once();
}

async function pollTelemetry() {
  try {
    const payload = await apiGet("/api/v2/telemetry", { timeout: 6000 });
    setState({ telemetry: payload, connected: true, failureCount: 0, lastUpdateAt: Date.now() });
    ingestSpark(payload);
    renderTopBar();
    evaluateAlerts(payload, state.nodes);
    notifyView();
    setConnBadge(true);
  } catch (err) {
    setState({ connected: false, failureCount: state.failureCount + 1 });
    setConnBadge(false, err);
    throw err;
  }
}

async function pollNodes() {
  try {
    const payload = await apiGet("/api/v2/nodes", { timeout: 6000 });
    const nodes = Array.isArray(payload && payload.nodes) ? payload.nodes : [];
    setState({ nodes });
    renderTopBar();
    evaluateAlerts(state.telemetry, nodes);
    notifyView();
  } catch (err) {
    /* node polling is best effort; telemetry keeps the view alive */
  }
}

function ingestSpark(telemetry) {
  if (!telemetry) return;
  const system = telemetry.system || {};
  pushSpark("cpu", system.cpu_pct, SPARK_LEN);
  pushSpark("ram", system.ram_pct, SPARK_LEN);
  const gpus = Array.isArray(telemetry.gpus) ? telemetry.gpus : [];
  gpus.forEach((gpu) => {
    if (!gpu) return;
    pushSpark(`temp-${gpu.index}`, gpu.temp_c, SPARK_LEN);
    pushSpark(`util-${gpu.index}`, gpu.util_pct, SPARK_LEN);
  });
}

function notifyView() {
  if (currentView && typeof currentView.update === "function") {
    try {
      currentView.update(state);
    } catch (err) {
      console.error("view update failed", err);
    }
  }
}

/* ------------------------------------------------------------------ */
/* top bar                                                             */
/* ------------------------------------------------------------------ */

function renderTopBar() {
  const summary = summarize(state.telemetry, state.nodes);
  state.summary = summary;
  const instance = (state.telemetry && state.telemetry.instance) || {};
  patchText(document.getElementById("host-label"), instance.label || CFG.machineLabel || "this machine");
  patchText(document.getElementById("sum-online"), `${summary.online}/${summary.total || summary.online}`);
  patchText(
    document.getElementById("sum-vram"),
    summary.gpus ? `${fmtMib(summary.vramUsed)} used · ${fmtMib(summary.vramFree)} free` : "no GPU data"
  );
  patchText(document.getElementById("sum-power"), summary.gpus ? `${fmtNum(summary.powerW, 0)} W` : "— W");
}

function setConnBadge(ok, err) {
  const badge = document.getElementById("conn-badge");
  if (!badge) return;
  badge.dataset.state = ok ? "live" : "down";
  if (ok) {
    patchText(badge, "live");
    badge.title = "Sampling live telemetry";
  } else {
    patchText(badge, state.failureCount > 1 ? "offline" : "reconnecting");
    badge.title = err && err.message ? err.message : "Connection lost";
  }
}

function wireTopBar() {
  const themeSelect = document.getElementById("theme-select");
  if (themeSelect) {
    themeSelect.value = state.prefs.theme;
    themeSelect.addEventListener("change", () => {
      applyTheme(themeSelect.value);
    });
  }

  const pause = document.getElementById("pause-switch");
  if (pause) {
    const sync = () => {
      const paused = state.prefs.paused;
      pause.dataset.state = paused ? "paused" : "live";
      pause.setAttribute("aria-pressed", String(paused));
      pause.textContent = paused ? "Paused" : "Live";
      if (paused) {
        if (telemetryPoller) telemetryPoller.stop();
        if (nodePoller) nodePoller.stop();
      } else {
        if (telemetryPoller) telemetryPoller.start();
        if (nodePoller) nodePoller.start();
      }
    };
    pause.addEventListener("click", () => {
      setPref("paused", !state.prefs.paused);
      sync();
    });
    sync();
    stateTogglePause = sync;
  }

  document.querySelectorAll(".view-tab").forEach((tab) => {
    tab.addEventListener("click", (event) => {
      event.preventDefault();
      navigate(tab.dataset.view);
    });
  });
}

let stateTogglePause = null;

/* ------------------------------------------------------------------ */
/* theme                                                               */
/* ------------------------------------------------------------------ */

export function applyTheme(theme, options = {}) {
  const next = ["steel", "avionics", "carbon", "cic"].includes(theme) ? theme : "steel";
  document.documentElement.dataset.theme = next;
  setPref("theme", next);
  const select = document.getElementById("theme-select");
  if (select && select.value !== next) select.value = next;
  /* charts.js listens for this event and repaints from the CSS variables */
  document.dispatchEvent(new CustomEvent("hfm:theme", { detail: { theme: next } }));
  redrawSparklines();
  if (options.silent) refreshAllThemes();
}

/* ------------------------------------------------------------------ */
/* keyboard + visibility                                               */
/* ------------------------------------------------------------------ */

const VIEW_KEYS = {
  1: "fleet", 2: "node", 3: "mcc", 4: "diagnostics", 5: "ailab",
  6: "topology", 7: "rack", 8: "presets",
};

function isTyping(target) {
  if (!target) return false;
  const tag = target.tagName ? target.tagName.toLowerCase() : "";
  return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable;
}

function wireKeyboard() {
  document.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (isTyping(event.target)) {
      if (event.key === "Escape" && event.target.tagName === "INPUT") event.target.blur();
      return;
    }
    if (VIEW_KEYS[event.key]) {
      event.preventDefault();
      navigate(VIEW_KEYS[event.key]);
      return;
    }
    if (event.key === "/") {
      event.preventDefault();
      const input = document.querySelector(".view input[type=search], .view input[type=text], .view input");
      if (input) input.focus();
      return;
    }
    if (event.key === "p" || event.key === "P") {
      event.preventDefault();
      setPref("paused", !state.prefs.paused);
      if (stateTogglePause) stateTogglePause();
      return;
    }
    if (event.key === "r" || event.key === "R") {
      event.preventDefault();
      refresh();
    }
  });
}

function wireVisibility() {
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      if (telemetryPoller) telemetryPoller.stop();
      if (nodePoller) nodePoller.stop();
      return;
    }
    if (state.prefs.paused) return;
    if (telemetryPoller) telemetryPoller.start();
    if (nodePoller) nodePoller.start();
    refresh();
    redrawSparklines();
  });
}

window.addEventListener("resize", debounce(() => redrawSparklines(), 150));

export function debounce(fn, wait) {
  let timer = null;
  return (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

export { CFG, REFRESH_MS, isNum };

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
