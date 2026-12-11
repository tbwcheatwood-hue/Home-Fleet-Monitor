/* Home Fleet Monitor — local alert monitor.
 *
 * Thresholds are evaluated in the browser from the telemetry payload only.
 * No server call, no external service. Optional chime + optional browser
 * notification, both off until the operator enables them.
 */

import { state, setPref, isNum } from "./state.js";

export const THRESHOLDS = {
  gpuTempC: 85,
  gpuTempCritC: 90,
  vramPct: 95,
  nodeOfflineS: 30,
};

const AUDIO_KEY = "hfm.alerts.audio";
const DISMISS_PREFIX = "hfm.alerts.dismiss.";
const CHIME_COOLDOWN_MS = 60000;

let audioContext = null;
let lastChimeAt = 0;
let initialized = false;
let current = [];
let onChange = null;

export function initAlerts(handler) {
  onChange = handler || null;
  if (initialized) return;
  initialized = true;
  document.addEventListener("click", unlockAudioOnce, { once: true, passive: true });
  document.addEventListener("keydown", unlockAudioOnce, { once: true });
}

function unlockAudioOnce() {
  if (!audioContext) {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (Ctor) audioContext = new Ctor();
  }
  if (audioContext && audioContext.state === "suspended") {
    audioContext.resume().catch(() => {});
  }
}

/** Evaluate thresholds against a telemetry payload plus the node list. */
export function evaluate(telemetry, nodes) {
  const alerts = [];
  const gpus = telemetry && Array.isArray(telemetry.gpus) ? telemetry.gpus : [];
  gpus.forEach((gpu) => {
    if (!gpu || !gpu.available) return;
    if (isNum(gpu.temp_c)) {
      if (gpu.temp_c >= THRESHOLDS.gpuTempCritC) {
        alerts.push({
          id: `temp-${gpu.index}`,
          severity: "crit",
          title: `${gpu.name} is at ${gpu.temp_c.toFixed(0)} °C`,
          detail: "Above the critical limit. Reduce load or improve airflow.",
        });
      } else if (gpu.temp_c > THRESHOLDS.gpuTempC) {
        alerts.push({
          id: `temp-${gpu.index}`,
          severity: "warn",
          title: `${gpu.name} is at ${gpu.temp_c.toFixed(0)} °C`,
          detail: "Above the 85 °C threshold.",
        });
      }
    }
    if (isNum(gpu.vram_used_pct) && gpu.vram_used_pct > THRESHOLDS.vramPct) {
      alerts.push({
        id: `vram-${gpu.index}`,
        severity: "warn",
        title: `${gpu.name} VRAM ${gpu.vram_used_pct.toFixed(0)}% used`,
        detail: "Above the 95% threshold. A new model may fail to load.",
      });
    }
  });

  const systems = telemetry && telemetry.system ? [telemetry.system] : [];
  if (systems.length && isNum(systems[0].ram_pct) && systems[0].ram_pct > 95) {
    alerts.push({
      id: "ram-self",
      severity: "warn",
      title: `System RAM ${systems[0].ram_pct.toFixed(0)}% used`,
      detail: "Above the 95% threshold.",
    });
  }

  for (const node of Array.isArray(nodes) ? nodes : []) {
    if (!node || node.id === "self" || node.online) continue;
    const age = isNum(node.last_seen_s) ? node.last_seen_s : Infinity;
    if (age > THRESHOLDS.nodeOfflineS) {
      alerts.push({
        id: `offline-${node.id}`,
        severity: "warn",
        title: `${node.label || node.id} is offline`,
        detail: `Not seen for ${Math.round(age)} seconds.`,
      });
    }
  }

  current = alerts.filter((alert) => !isDismissed(alert.id));
  renderBanner();
  updateBadge();
  if (current.length && state.prefs.mute === false) maybeChime();
  return current;
}

export function activeAlerts() {
  return current.slice();
}

function isDismissed(id) {
  try {
    const stamp = Number(localStorage.getItem(DISMISS_PREFIX + id) || 0);
    return stamp > Date.now() - 15 * 60 * 1000;
  } catch (err) {
    return false;
  }
}

function dismiss(id) {
  try {
    localStorage.setItem(DISMISS_PREFIX + id, String(Date.now()));
  } catch (err) {
    /* storage unavailable */
  }
}

function renderBanner() {
  const banner = document.getElementById("alert-banner");
  if (!banner) return;
  const text = document.getElementById("alert-text");
  const top = current[0];
  if (!top) {
    banner.hidden = true;
    banner.dataset.severity = "";
    return;
  }
  banner.hidden = false;
  banner.dataset.severity = top.severity;
  const extra = current.length > 1 ? ` (+${current.length - 1} more)` : "";
  if (text) text.textContent = `${top.title}${extra}`;
}

function updateBadge() {
  const badge = document.getElementById("alert-badge");
  const count = document.getElementById("alert-count");
  if (badge) badge.hidden = current.length === 0;
  if (count) count.textContent = String(current.length);
}

function maybeChime() {
  const now = Date.now();
  if (now - lastChimeAt < CHIME_COOLDOWN_MS) return;
  lastChimeAt = now;
  playChime();
}

/** Two-tone Web Audio chime; never runs before a user gesture. */
export function playChime() {
  if (!audioContext || state.prefs.mute) return;
  try {
    const now = audioContext.currentTime;
    const gain = audioContext.createGain();
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.08, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.45);
    gain.connect(audioContext.destination);
    [880, 660].forEach((freq, index) => {
      const osc = audioContext.createOscillator();
      osc.type = "sine";
      osc.frequency.value = freq;
      osc.connect(gain);
      osc.start(now + index * 0.16);
      osc.stop(now + 0.3 + index * 0.16);
    });
  } catch (err) {
    /* audio is optional */
  }
}

/** Optional OS-level notification, only when permission is already granted. */
export function maybeNotify(alert) {
  if (!alert || state.prefs.mute) return;
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
  try {
    new Notification("Home Fleet Monitor", { body: alert.title, tag: alert.id });
  } catch (err) {
    /* notifications are optional */
  }
}

export function toggleMute() {
  const next = !state.prefs.mute;
  setPref("mute", next);
  const button = document.getElementById("alert-mute");
  if (button) {
    button.dataset.muted = String(next);
    button.setAttribute("aria-pressed", String(!next));
    button.textContent = next ? "Chime off" : "Chime on";
  }
  try {
    localStorage.setItem(AUDIO_KEY, String(!next));
  } catch (err) {
    /* storage unavailable */
  }
  return next;
}

export function wireAlertControls() {
  const dismissButton = document.getElementById("alert-dismiss");
  if (dismissButton) {
    dismissButton.addEventListener("click", () => {
      const top = current[0];
      if (top) {
        dismiss(top.id);
        current = current.filter((a) => a.id !== top.id);
        renderBanner();
        updateBadge();
      }
    });
  }
  const muteButton = document.getElementById("alert-mute");
  if (muteButton) {
    const stored = (() => {
      try {
        return localStorage.getItem(AUDIO_KEY);
      } catch (err) {
        return null;
      }
    })();
    const muted = stored === null ? state.prefs.mute : stored !== "true";
    state.prefs.mute = muted;
    muteButton.dataset.muted = String(muted);
    muteButton.setAttribute("aria-pressed", String(!muted));
    muteButton.textContent = muted ? "Chime off" : "Chime on";
    muteButton.addEventListener("click", () => {
      unlockAudioOnce();
      toggleMute();
    });
  }
  return onChange;
}
