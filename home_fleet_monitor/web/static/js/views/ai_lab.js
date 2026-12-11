/* AI Lab — discovered model registry plus a bounded local chat box. */

import { esc, patchText } from "../state.js";
import { apiGet, apiPost } from "../api.js";

let root = null;
let ctxRef = null;
let registry = [];
let filter = "";

export function render(el, ctx) {
  root = el;
  ctxRef = ctx;
  el.innerHTML = `
    <header class="view-head">
      <div>
        <h2>AI Lab</h2>
        <p class="view-sub">Models discovered on this fleet. Chat goes only to a local endpoint you configured.</p>
      </div>
      <button class="btn btn-quiet" type="button" data-action="reload">Refresh registry</button>
    </header>

    <section class="panel">
      <header class="chart-head">
        <h3>Model registry</h3>
        <input class="input search" type="search" placeholder="filter model, server, node…" data-role="search">
      </header>
      <div data-role="registry"></div>
    </section>

    <section class="panel">
      <h3>Chat</h3>
      <p class="panel-sub">Plain request to a configured local server. No key, no cloud.</p>
      <div class="chat-log" data-role="log"></div>
      <div class="chat-row">
        <input class="input mono" type="text" placeholder="Ask the local model…" data-role="prompt">
        <button class="btn btn-primary" type="button" data-action="send">Send</button>
      </div>
    </section>`;

  const search = el.querySelector('[data-role="search"]');
  if (search) {
    search.addEventListener("input", () => {
      filter = search.value.trim().toLowerCase();
      paintRegistry();
    });
  }
  el.querySelector('[data-action="reload"]').addEventListener("click", loadRegistry);
  const send = el.querySelector('[data-action="send"]');
  const prompt = el.querySelector('[data-role="prompt"]');
  send.addEventListener("click", () => sendChat(prompt));
  prompt.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      sendChat(prompt);
    }
  });
  loadRegistry();
}

async function loadRegistry() {
  if (!root) return;
  const host = root.querySelector('[data-role="registry"]');
  try {
    const payload = await apiGet("/api/v2/ai-lab/registry", { timeout: 8000 });
    registry = Array.isArray(payload && payload.models) ? payload.models : [];
    paintRegistry();
  } catch (err) {
    registry = [];
    if (host) {
      host.innerHTML = `<p class="empty-state">Registry unavailable: ${esc(err.message)}</p>`;
    }
  }
}

function paintRegistry() {
  const host = root && root.querySelector('[data-role="registry"]');
  if (!host) return;
  const rows = registry.filter((row) => {
    if (!filter) return true;
    return `${row.model || ""} ${row.server || ""} ${row.node || ""}`.toLowerCase().includes(filter);
  });
  if (!rows.length) {
    host.innerHTML = '<p class="empty-state">No models found. Start a local inference server or check the fleet peers.</p>';
    return;
  }
  host.innerHTML = `
    <table class="registry-table">
      <thead><tr><th>Node</th><th>Server</th><th>Model</th><th>State</th><th>VRAM</th></tr></thead>
      <tbody>
        ${rows
          .map(
            (row) => `<tr>
              <td>${esc(row.node || "—")}</td>
              <td>${esc(row.server || "—")}</td>
              <td class="mono">${esc(row.model || "—")}</td>
              <td><span class="state-chip" data-state="${esc(row.state || "unknown")}">${esc(
                row.state || "unknown"
              )}</span></td>
              <td class="mono">${row.vram_mib ? `${Number(row.vram_mib).toFixed(0)} MiB` : "—"}</td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
}

function appendLine(kind, text) {
  const log = root && root.querySelector('[data-role="log"]');
  if (!log) return;
  const line = document.createElement("div");
  line.className = `chat-line chat-${kind}`;
  line.textContent = text;
  log.appendChild(line);
  log.scrollTop = log.scrollHeight;
}

async function sendChat(promptInput) {
  if (!root || !promptInput) return;
  const text = promptInput.value.trim();
  if (!text) return;
  const button = root.querySelector('[data-action="send"]');
  appendLine("user", text);
  promptInput.value = "";
  button.disabled = true;
  appendLine("system", "Waiting for the local server…");
  const log = root.querySelector('[data-role="log"]');
  const pending = log.lastElementChild;
  try {
    const result = await apiPost(
      "/api/v2/ai-lab/chat",
      { messages: [{ role: "user", content: text }] },
      { timeout: 65000 }
    );
    const answer =
      (result && (result.reply || result.content || (result.message && result.message.content))) ||
      (result && result.text) ||
      (result && result.ok === false ? result.message : "Empty reply from the local server.");
    if (pending) pending.remove();
    appendLine("assistant", String(answer));
  } catch (err) {
    if (pending) pending.remove();
    appendLine("error", `Chat unavailable: ${err.message}`);
  } finally {
    button.disabled = false;
  }
}

export function update() {
  /* registry refreshes on demand */
}

export function destroy() {
  root = null;
  ctxRef = null;
  registry = [];
  filter = "";
}
