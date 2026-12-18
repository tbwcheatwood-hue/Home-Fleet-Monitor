# Changelog

All notable changes to Home Fleet Monitor are documented in this file.

## [Unreleased]

### Added

- Topology and Rack cockpit views: a zoomable device map, subnet/VLAN/site/link filters, rack elevations and port-to-port cables
- Optional LAN, Docker, Proxmox and Zigbee/Z-Wave importers that attach facts without renaming or deleting fleet peers
- Per-device Markdown docs with a notes section that regeneration does not overwrite
- Optional loopback MCP endpoint at `/mcp` (off until enabled)
- Eight built-in node presets, custom preset import/export, and non-destructive apply
- Tailscale mesh edges (direct, peer relay, DERP) and a local AI runtime probe for LM Studio, Ollama and ComfyUI
- Six canvas arrangement presets, saved layout snapshots, and auto-naming that leaves manual names untouched

## [v4.0.0] — 2026-12-11

One implementation. The cockpit in `home_fleet_monitor/` is now the only
dashboard, and the duplicated v3 code is removed.

### Added

- Per-GPU history series in `GET /api/v2/history` and a GPU picker in Node Detail
- Hub and `--agent` modes with one frozen telemetry payload
- Local SQLite history (10 s and 60 s rollups, 7–30 day retention)
- Model Control VRAM-fit estimate, deterministic diagnostics and the AI Lab registry
- Vendored uPlot charts, four themes and a package/CI setup

### Removed

- The v3 sampler, GPU, MCC, fleet, AI and diagnostics modules
- The v3 dashboard (`templates/index.html`, `static/js/app.js`, `static/css/style.css`)
- The 4.6 MB Plotly bundle and the `ai-lab/` companion copy
- `--legacy` in both launchers

### Changed

- `run_monitor.py` is a thin shim that forwards to `home_fleet_monitor.main`
- Old `--no-discovery` and `--debug` flags are accepted and ignored
- Settings and history live in the user data directory, not the checkout

## [v3.3.1] — 2026-11-23

Stable release of AI Diagnostics plus streaming-timeout and diagnostic-lookup
fixes. Merged from `feature/ai-diagnostics-v3.3`. Companion **FOXAI AI Lab
v1.3.1** is published separately at
[kayock/FOXAI-AI-Lab](https://github.com/kayock/FOXAI-AI-Lab).

### Fixed

- Soft-match diagnostic record lookup (`GET /api/diagnostics/record/<id>?soft=1`)
  so transcription typos (for example `a822…` → `a82d…`) still resolve
- `#mcc?diag=<id>` deep links open MCC and retrieve the linked record (not only
  the modal shell)
- Stop-reason / troubleshooting distinguish `timeout_kind`
  (`connection`, `first_token`, `stream_inactivity`, `total`, `nonstream_total`)
- Remote peer loopback endpoints resolve to fleet host for diagnostics inspect
  (from `4d493b2`)

### Verified live

- DeepSeek Q8 extended stream via AI Lab: 895 tokens, 255.6s, 3.53 tok/s,
  normal completion; diagnostic `0baa669fdd5b` retrieved in Home Fleet Monitor
- Three-machine fleet connectivity preserved; inference services not restarted

## [v3.3.0] — 2026-11-23

AI Diagnostics & Troubleshooting Center (pre-release station deploy from
`feature/ai-diagnostics-v3.3`). Read-only by default; does not alter inference
configurations or restart inference services.

Station deploy commit: `3c9acc0` + `APP_VERSION=3.3.0` bump. AI Lab runtime
`/home/kayock/Applications/FoxaiAiLab` at v1.3.0.

### Added

- **Model Configuration Inspector** — Diagnostics button on MCC cards; live
  read-only inspection via Ollama `/api/show`+`/api/ps`, llama.cpp `/props`,
  LM Studio and Lemonade capability-aware probes
- **Inference request metadata** — stop-reason classification, token accounting,
  timing, bounded local history (`diagnostic_history.json`)
- **FOXAI AI Lab bridge** — chat/compare posts metadata-only records to
  `/api/diagnostics/ingest`; UI shows stop reason + Diagnostics link
- **Streaming diagnostics** — Ollama NDJSON and OpenAI SSE emit exactly one
  final record (including interrupted / cancelled / timed-out streams)
- **Rules-based troubleshooting** — deterministic findings (output limit,
  context, timeout, connection, model unavailable, slow generation)
- **Configuration conflict detection** — distinguishes intentional overrides vs
  potential conflicts across model/server/profile/request layers
- **Performance history** — completed/failed counts, avg tok/s, timeouts,
  output-limit occurrences (from captured requests only)
- **Diagnostic reports** — Copy text / Export JSON with privacy sanitization

### Fixed (AI Lab)

- Removed hard-coded Direct Chat `max_tokens: 96` and Compare `max_tokens: 64`
- Direct Chat / Compare: **Maximum Output Tokens** = model default or custom
- Model-default mode omits Ollama `num_predict` and OpenAI `max_tokens`
- Compact per-response diagnostic summary with Home Fleet Monitor deep link
- `request_id` de-duplication on diagnostics ingest

### Safety / non-goals

- Never invents missing values; unknown fields labeled explicitly
- Does not store prompts, responses, or credentials
- Does not load/unload models, change contexts, or restart inference services
- Not deployed to production without explicit approval

## [v3.2.2] — 2026-11-23

Stable Model Control Center release: fleet-wide server registration, accurate
management eligibility, persistent model profiles, and documented separation of
model management from inference-server process control.

### Added

- **Configure Fleet Management** wizard — discover servers across the fleet,
  preview readiness, select eligible servers, and register them with explicit
  confirmation
- **Server-level registration** — register each inference server once; associated
  model cards inherit management capabilities
- **Remote adoption** — register peers through the existing `allow_control`
  proxy (`/api/ai/.../adopt`) without a separate remote-execution stack
- **Management summary** — servers discovered/registered/needing setup vs
  models discovered/manageable/needing setup
- **Needs Setup** filter and server-oriented setup entry points on model cards
- **Profile inventory sync** — non-destructive create/update with stable
  multi-machine identities; offline profiles preserved
- Friendly names, tags, notes, protected-model confirmations, and unverified
  application-association labels
- Settings apply modes: Save Profile, Apply Supported Changes, Apply With Restart
  (known startup flags only; unknown launch args preserved)
- Corrected resource labels (model RAM vs server RSS vs machine memory/GPU)

### Changed

- Management eligibility prefers registration state before remote-control messaging
- New registrations leave `exe` blank so discovery noise cannot grant process control
- Dashboard static assets are cache-busted by app version; index uses `no-store`
- Documentation clarifies single-machine, multi-machine, and mixed OS fleets

### Safety / non-goals

- Registration does **not** start, stop, restart, load, unload, or download models
- Remote control remains opt-in per fleet machine
- No authentication gates added
- Request preferences are not silently applied to unrelated applications

### Known limitations

- llama-server has no unload-while-running; restart-based switching requires
  configured process control (executable path)
- vLLM / SGLang / generic OpenAI endpoints remain monitoring-focused for model
  management
- Apply With Restart that rewrites startup args applies on the machine that owns
  `ai_servers.json` (not proxied as a silent remote config rewrite)
- Peer Home Fleet Monitor instances must expose the adopt API for remote registration

## [v3.2.1] — 2026-11-22

Profile sync hardening, legacy profile merge, and UI cache-busting for the
Model Control Center.

## [v3.2.0] — 2026-11-22

Initial Model Control Center: fleet inventory cards, Simple/Advanced/Expert
modes, profile storage, settings preview, and remote load/unload when allowed.

## Earlier

See Git history for v3.0.x / v3.1.x system monitoring, AI discovery, and fleet
features.
