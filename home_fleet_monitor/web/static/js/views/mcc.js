/* Model Control — VRAM-fit strip and one-click load on the best node. */

import { esc, fmtMib, isNum, patchText } from "../state.js";
import { apiGet, apiPost } from "../api.js";

let root = null;
let ctxRef = null;
let lastFit = null;

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  el.innerHTML = `
    <header class="view-head">
      <div>
        <h2>Model Control</h2>
        <p class="view-sub">Estimate a model's weight and KV-cache footprint before you load it.</p>
      </div>
      <button class="btn btn-quiet" type="button" data-action="cards">Refresh nodes</button>
    </header>

    <section class="panel">
      <div class="fit-form">
        <label class="field">
          <span class="field-label">Model size (MiB)</span>
          <input class="input mono" type="number" min="128" step="128" value="5200" data-role="model-size">
        </label>
        <label class="field">
          <span class="field-label">Context tokens</span>
          <input class="input mono" type="number" min="512" step="512" value="8192" data-role="context">
        </label>
        <label class="field">
          <span class="field-label">KV cache (MiB / 1k tokens)</span>
          <input class="input mono" type="number" min="8" step="8" value="120" data-role="kv">
        </label>
        <button class="btn btn-primary" type="button" data-action="fit">Check fit</button>
      </div>
      <p class="fit-result" data-role="fit-summary" role="status">No evaluation yet.</p>
    </section>

    <section class="panel">
      <header class="chart-head">
        <h3>Free VRAM per node</h3>
        <span class="muted" data-role="cards-note">—</span>
      </header>
      <div class="vram-strip" data-role="cards">
        <p class="empty-state">Loading node inventory…</p>
      </div>
    </section>

    <section class="panel">
      <header class="chart-head">
        <h3>Fit result</h3>
        <button class="btn btn-primary" type="button" data-action="load" disabled>Load on Best Node</button>
      </header>
      <div class="fit-table" data-role="fit"></div>
    </section>`;

  el.querySelector('[data-action="fit"]').addEventListener("click", evaluateFit);
  el.querySelector('[data-action="load"]').addEventListener("click", loadBest);
  el.querySelector('[data-action="cards"]').addEventListener("click", loadCards);
  loadCards();
}

function readInputs() {
  const num = (role, fallback) => {
    const input = root.querySelector(`[data-role="${role}"]`);
    const value = input ? Number(input.value) : NaN;
    return Number.isFinite(value) && value > 0 ? value : fallback;
  };
  return {
    model_size_mib: num("model-size", 5200),
    context_tokens: Math.round(num("context", 8192)),
    kv_mib_per_1k_tokens: num("kv", 120),
  };
}

async function loadCards() {
  if (!root) return;
  const host = root.querySelector('[data-role="cards"]');
  const note = root.querySelector('[data-role="cards-note"]');
  try {
    const payload = await apiGet("/api/v2/mcc/cards", { timeout: 8000 });
    const cards = Array.isArray(payload && payload.cards) ? payload.cards : [];
    patchText(note, cards.length ? `${cards.length} GPU${cards.length === 1 ? "" : "s"} online` : "");
    if (!cards.length) {
      host.innerHTML = '<p class="empty-state">No usable GPU memory reported by any node.</p>';
      return;
    }
    host.innerHTML = cards
      .map((card) => {
        const pct = isNum(card.total_mib) && card.total_mib > 0 ? (card.free_mib / card.total_mib) * 100 : 0;
        return `<article class="vram-card">
          <header>
            <span class="vram-node">${esc(card.node)}</span>
            <span class="vram-gpu">${esc(card.gpu || "GPU")}</span>
          </header>
          <div class="vram-bar" data-state="${pct < 10 ? "crit" : pct < 25 ? "warn" : "ok"}">
            <span class="vram-fill" style="width:${Math.max(0, Math.min(100, pct)).toFixed(1)}%"></span>
          </div>
          <footer>
            <span>${isNum(card.free_mib) ? `${fmtMib(card.free_mib)} free` : "free —"}</span>
            <span>${isNum(card.total_mib) ? fmtMib(card.total_mib) : "—"}</span>
          </footer>
        </article>`;
      })
      .join("");
  } catch (err) {
    if (note) patchText(note, "unavailable");
    host.innerHTML = `<p class="empty-state">Node inventory unavailable: ${esc(err.message)}</p>`;
  }
}

async function evaluateFit() {
  if (!root) return;
  const summary = root.querySelector('[data-role="fit-summary"]');
  const host = root.querySelector('[data-role="fit"]');
  const loadButton = root.querySelector('[data-action="load"]');
  patchText(summary, "Evaluating…");
  try {
    const result = await apiPost("/api/v2/mcc/fit", readInputs(), { timeout: 8000 });
    lastFit = result;
    const rows = Array.isArray(result && result.per_node) ? result.per_node : [];
    patchText(
      summary,
      result && result.recommended_node
        ? `Best node: ${result.recommended_node} · ${result.status} · headroom ${fmtMib(result.headroom_mib)}`
        : `No node can host this model (${result && result.status ? result.status : "unknown"}).`
    );
    if (loadButton) loadButton.disabled = !(result && result.recommended_node) || result.status === "oom_risk";
    host.innerHTML = rows.length
      ? `<table class="fit-table-inner">
          <thead><tr><th>Node</th><th>GPU</th><th>Free</th><th>Required</th><th>Headroom</th><th>Fit</th></tr></thead>
          <tbody>${rows
            .map(
              (row) => `<tr>
                <td>${esc(row.node)}</td>
                <td>${esc(row.gpu || "—")}</td>
                <td class="mono">${isNum(row.free_mib) ? fmtMib(row.free_mib) : "—"}</td>
                <td class="mono">${isNum(row.required_mib) ? fmtMib(row.required_mib) : "—"}</td>
                <td class="mono">${isNum(row.headroom_mib) ? fmtMib(row.headroom_mib) : "—"}</td>
                <td><span class="fit-badge" data-state="${esc(row.status)}">${fitLabel(row.status)}</span></td>
              </tr>`
            )
            .join("")}</tbody>
        </table>`
      : '<p class="empty-state">No nodes reported memory.</p>';
  } catch (err) {
    lastFit = null;
    patchText(summary, `Fit check failed: ${err.message}`);
    if (loadButton) loadButton.disabled = true;
    host.innerHTML = "";
  }
}

function fitLabel(status) {
  if (status === "fits") return "Fits";
  if (status === "tight") return "Tight";
  if (status === "oom_risk") return "OOM Risk";
  if (status === "offline") return "Offline";
  return "Unknown";
}

async function loadBest() {
  if (!root || !lastFit || !lastFit.recommended_node) return;
  const button = root.querySelector('[data-action="load"]');
  const summary = root.querySelector('[data-role="fit-summary"]');
  button.disabled = true;
  patchText(summary, `Requesting load on ${lastFit.recommended_node}…`);
  try {
    const result = await apiPost(
      "/api/v2/mcc/load",
      {
        node: lastFit.recommended_node,
        model: lastFit.model || "",
        model_size_mib: lastFit.required_mib,
      },
      { timeout: 30000 }
    );
    patchText(summary, (result && result.message) || "Load request sent.");
  } catch (err) {
    patchText(summary, `Load refused: ${err.message}`);
  } finally {
    button.disabled = false;
  }
}

export function update() {
  /* node strip refreshes on demand; live VRAM is visible in Fleet Matrix */
}

export function destroy() {
  root = null;
  ctxRef = null;
  lastFit = null;
}
