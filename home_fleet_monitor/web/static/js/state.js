/* Home Fleet Monitor — reactive store, preferences and formatting helpers.
 * Vanilla ES module, no build step, no framework.
 */

const PREFS_KEY = "hfm.prefs.v4";
const MAX_SPARK = 90;

/* ------------------------------------------------------------------ */
/* state                                                               */
/* ------------------------------------------------------------------ */

export const state = {
  telemetry: null,
  nodes: [],
  failureCount: 0,
  connected: false,
  lastUpdateAt: 0,
  prefs: {
    theme: "steel",
    view: "fleet",
    paused: false,
    mute: false,
    range: "15m",
  },
  summary: { online: 0, total: 0, vramUsed: 0, vramFree: 0, powerW: 0, gpus: 0 },
  spark: new Map(),
  alerts: [],
  dismissals: new Map(),
};

const listeners = new Set();

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function notify() {
  for (const fn of listeners) {
    try {
      fn(state);
    } catch (err) {
      console.error("store listener failed", err);
    }
  }
}

/** Shallow-merge a patch into the store and notify subscribers once. */
export function setState(patch) {
  Object.assign(state, patch);
  notify();
}

/* ------------------------------------------------------------------ */
/* preferences (localStorage only)                                     */
/* ------------------------------------------------------------------ */

export function loadPrefs() {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    if (!raw) return state.prefs;
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object") {
      for (const key of Object.keys(state.prefs)) {
        if (key in parsed) state.prefs[key] = parsed[key];
      }
    }
  } catch (err) {
    /* private mode / corrupt value: defaults are fine */
  }
  return state.prefs;
}

export function savePrefs() {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(state.prefs));
  } catch (err) {
    /* storage unavailable: nothing to do */
  }
}

export function setPref(key, value) {
  if (state.prefs[key] === value) return;
  state.prefs[key] = value;
  savePrefs();
  notify();
}

/* ------------------------------------------------------------------ */
/* formatting                                                          */
/* ------------------------------------------------------------------ */

const UNITS = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];

export function esc(value) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function isNum(value) {
  return typeof value === "number" && Number.isFinite(value);
}

export function fmtBytes(bytes) {
  if (!isNum(bytes) || bytes < 0) return "—";
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${UNITS[unit]}`;
}

export function fmtMib(mib) {
  if (!isNum(mib)) return "—";
  return fmtBytes(mib * 1024 * 1024);
}

export function fmtRate(bps) {
  if (!isNum(bps)) return "—";
  return `${fmtBytes(bps)}/s`;
}

export function fmtPct(value, digits = 1) {
  if (!isNum(value)) return "—";
  return `${value.toFixed(digits)}%`;
}

export function fmtNum(value, digits = 0) {
  if (!isNum(value)) return "—";
  return value.toFixed(digits);
}

export function fmtUptime(seconds) {
  if (!isNum(seconds) || seconds < 0) return "—";
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const pad = (n) => String(n).padStart(2, "0");
  if (days > 0) return `${days}d ${pad(hours)}:${pad(mins)}`;
  return `${pad(hours)}:${pad(mins)}:${pad(total % 60)}`;
}

export function fmtAge(seconds) {
  if (!isNum(seconds)) return "—";
  if (seconds < 1.5) return "now";
  if (seconds < 60) return `${Math.round(seconds)}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  return `${Math.floor(seconds / 3600)}h ago`;
}

export function fmtClock(date = new Date()) {
  return date.toLocaleTimeString([], { hour12: false });
}

export function stateClass(value, warn, crit) {
  if (!isNum(value)) return "";
  if (value >= crit) return "crit";
  if (value >= warn) return "warn";
  return "ok";
}

export function clamp(value, low, high) {
  return Math.max(low, Math.min(high, value));
}

/* ------------------------------------------------------------------ */
/* diffed DOM patching                                                 */
/* ------------------------------------------------------------------ */

export function patchText(el, text) {
  if (!el) return;
  const next = String(text);
  if (el.textContent !== next) el.textContent = next;
}

export function patchClass(el, className) {
  if (!el) return;
  if (el.className !== className) el.className = className;
}

export function patchAttr(el, name, value) {
  if (!el) return;
  const next = value === null || value === undefined ? "" : String(value);
  if (el.getAttribute(name) !== next) el.setAttribute(name, next);
}

export function patchWidth(el, pct) {
  if (!el) return;
  const next = `${clamp(isNum(pct) ? pct : 0, 0, 100).toFixed(1)}%`;
  if (el.style.width !== next) el.style.width = next;
}

export function patchHidden(el, hidden) {
  if (!el) return;
  el.hidden = Boolean(hidden);
}

/* ------------------------------------------------------------------ */
/* derived data                                                        */
/* ------------------------------------------------------------------ */

export function summarize(telemetry, nodes) {
  const list = Array.isArray(nodes) ? nodes : [];
  let online = 0;
  for (const node of list) {
    if (node && node.online) online += 1;
  }
  const selfOnline = Boolean(telemetry);
  let vramUsed = 0;
  let vramFree = 0;
  let powerW = 0;
  let gpus = 0;
  const gpuList = telemetry && Array.isArray(telemetry.gpus) ? telemetry.gpus : [];
  for (const gpu of gpuList) {
    if (!gpu || !gpu.available) continue;
    gpus += 1;
    if (isNum(gpu.mem_used_mib)) vramUsed += gpu.mem_used_mib;
    if (isNum(gpu.vram_free_mib)) vramFree += gpu.vram_free_mib;
    if (isNum(gpu.power_w)) powerW += gpu.power_w;
  }
  return {
    online: online + (selfOnline && !list.some((n) => n && n.id === "self") ? 1 : 0),
    total: list.length + (selfOnline && !list.some((n) => n && n.id === "self") ? 1 : 0),
    vramUsed,
    vramFree,
    powerW,
    gpus,
  };
}

/** Append to a bounded in-memory series used by the overview sparklines. */
export function pushSpark(key, value, len = MAX_SPARK) {
  let series = state.spark.get(key);
  if (!series) {
    series = [];
    state.spark.set(key, series);
  }
  series.push(isNum(value) ? value : null);
  const limit = Math.max(8, len);
  while (series.length > limit) series.shift();
  return series;
}

export function sparkFor(key) {
  return state.spark.get(key) || [];
}

export function modelForNode(telemetry, gpuIndex) {
  const models = telemetry && Array.isArray(telemetry.models) ? telemetry.models : [];
  const loaded = models.filter((m) => m && m.state === "loaded");
  if (!loaded.length) return null;
  if (loaded.length === 1) return loaded[0];
  return loaded[gpuIndex % loaded.length] || loaded[0];
}
