/* Diagnostics — deterministic local checks and a local analysis summary. */

import { esc, fmtAge, isNum, patchText } from "../state.js";
import { apiGet, apiPost } from "../api.js";

let root = null;
let ctxRef = null;
let checks = [];

const SEVERITY_ORDER = { crit: 0, warn: 1, unknown: 2, ok: 3 };

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  el.innerHTML = `
    <header class="view-head">
      <div>
        <h2>Diagnostics</h2>
        <p class="view-sub">Deterministic checks against live telemetry. Nothing leaves this machine.</p>
      </div>
      <div class="head-right">
        <button class="btn btn-quiet" type="button" data-action="reload">Re-run checks</button>
        <button class="btn btn-primary" type="button" data-action="analyze">Analyze</button>
      </div>
    </header>
    <div class="diag-summary" data-role="summary">Running checks…</div>
    <section class="panel">
      <div class="diag-list" data-role="list"></div>
    </section>
    <section class="panel" data-role="report-panel" hidden>
      <header class="chart-head">
        <h3>Local analysis</h3>
        <span class="muted" data-role="report-sev"></span>
      </header>
      <p class="report-headline" data-role="report-headline"></p>
      <ul class="report-bullets" data-role="report-bullets"></ul>
    </section>`;

  el.querySelector('[data-action="reload"]').addEventListener("click", loadChecks);
  el.querySelector('[data-action="analyze"]').addEventListener("click", analyze);
  loadChecks();
}

async function loadChecks() {
  if (!root) return;
  const summary = root.querySelector('[data-role="summary"]');
  const list = root.querySelector('[data-role="list"]');
  try {
    const payload = await apiGet("/api/v2/diagnostics/checks", { timeout: 8000 });
    checks = Array.isArray(payload && payload.checks) ? payload.checks : [];
    const counts = checks.reduce((acc, check) => {
      acc[check.severity] = (acc[check.severity] || 0) + 1;
      return acc;
    }, {});
    patchText(
      summary,
      checks.length
        ? `${checks.length} checks · ${counts.crit || 0} critical · ${counts.warn || 0} warning · ${counts.ok || 0} ok`
        : "No checks reported."
    );
    paint();
  } catch (err) {
    checks = [];
    patchText(summary, `Checks unavailable: ${err.message}`);
    list.innerHTML = '<p class="empty-state">Diagnostics need the hub. Agent mode serves telemetry only.</p>';
  }
}

function paint() {
  const list = root && root.querySelector('[data-role="list"]');
  if (!list) return;
  if (!checks.length) {
    list.innerHTML = '<p class="empty-state">No checks reported.</p>';
    return;
  }
  const sorted = checks.slice().sort((a, b) => {
    const left = SEVERITY_ORDER[a.severity] === undefined ? 4 : SEVERITY_ORDER[a.severity];
    const right = SEVERITY_ORDER[b.severity] === undefined ? 4 : SEVERITY_ORDER[b.severity];
    return left - right;
  });
  list.innerHTML = sorted
    .map(
      (check) => `<article class="diag-row" data-state="${esc(check.severity || "unknown")}">
        <span class="diag-sev">${esc(check.severity || "unknown")}</span>
        <div class="diag-body">
          <h4>${esc(check.title || check.id || "check")}</h4>
          <p>${esc(check.detail || "")}</p>
        </div>
        <span class="diag-source">${esc(check.source || "")}</span>
      </article>`
    )
    .join("");
}

async function analyze() {
  if (!root) return;
  const button = root.querySelector('[data-action="analyze"]');
  const panel = root.querySelector('[data-role="report-panel"]');
  button.disabled = true;
  try {
    const payload = await apiPost("/api/v2/diagnostics/report", { checks }, { timeout: 15000 });
    const report = (payload && payload.report) || {};
    panel.hidden = false;
    patchText(root.querySelector('[data-role="report-sev"]'), report.severity || "ok");
    patchText(root.querySelector('[data-role="report-headline"]'), report.headline || "No findings.");
    const bullets = Array.isArray(report.bullets) ? report.bullets : [];
    root.querySelector('[data-role="report-bullets"]').innerHTML = bullets.length
      ? bullets.map((line) => `<li>${esc(line)}</li>`).join("")
      : "<li>Nothing to flag.</li>";
  } catch (err) {
    panel.hidden = false;
    patchText(root.querySelector('[data-role="report-sev"]'), "unavailable");
    patchText(root.querySelector('[data-role="report-headline"]'), `Analysis unavailable: ${err.message}`);
    root.querySelector('[data-role="report-bullets"]').innerHTML = "";
  } finally {
    button.disabled = false;
  }
}

export function update() {
  /* checks are explicit; no per-tick churn */
}

export function destroy() {
  root = null;
  ctxRef = null;
  checks = [];
}
