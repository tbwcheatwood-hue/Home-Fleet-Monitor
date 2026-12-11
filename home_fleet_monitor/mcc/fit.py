"""Smart VRAM-fit evaluation for the Model Control Center.

Pure functions: no I/O, no network, no clocks. Callers pass live node snapshots
and get an honest estimate back. A number the node did not report stays
``None``; nothing is invented.
"""

from __future__ import annotations

from typing import Any

from ..collectors.base import safe_float

#: Extra VRAM a runtime needs for buffers, CUDA context, fragmentation.
RUNTIME_OVERHEAD_MIB = 256.0
#: Default KV-cache cost used when the caller does not say.
DEFAULT_KV_MIB_PER_1K_TOKENS = 120.0
DEFAULT_CONTEXT_TOKENS = 8192
#: Below this share of free VRAM (after the estimate) a load is "tight".
TIGHT_FRACTION = 0.15


def estimate_required_mib(model_size_mib: float,
                          context_tokens: float = DEFAULT_CONTEXT_TOKENS,
                          kv_mib_per_1k_tokens: float = DEFAULT_KV_MIB_PER_1K_TOKENS,
                          overhead_mib: float = RUNTIME_OVERHEAD_MIB) -> float:
    """Model weights + KV cache + runtime overhead, in MiB."""
    context = max(0.0, float(context_tokens))
    kv = max(0.0, float(kv_mib_per_1k_tokens))
    return float(model_size_mib) + (context / 1000.0) * kv + float(overhead_mib)


def _gpus_of(node: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(node, dict):
        return []
    snapshot = node.get("snapshot")
    if isinstance(snapshot, dict):
        gpus = snapshot.get("gpus")
    else:
        gpus = node.get("gpus")
    if not isinstance(gpus, list):
        return []
    return [g for g in gpus if isinstance(g, dict)]


def _status_for(headroom: float, free: float) -> str:
    if headroom < 0:
        return "oom_risk"
    if free > 0 and headroom < free * TIGHT_FRACTION:
        return "tight"
    return "fits"


def evaluate_fit(request: dict[str, Any],
                 nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the documented ``POST /api/v2/mcc/fit`` payload.

    Raises ``ValueError`` when ``model_size_mib`` is missing or not a number;
    the HTTP layer turns that into a 400.
    """
    request = request or {}
    model_size = safe_float(request.get("model_size_mib"))
    if model_size is None or model_size < 0:
        raise ValueError("model_size_mib must be a positive number")
    context = safe_float(request.get("context_tokens"))
    kv = safe_float(request.get("kv_mib_per_1k_tokens"))
    required = estimate_required_mib(
        model_size,
        DEFAULT_CONTEXT_TOKENS if context is None else context,
        DEFAULT_KV_MIB_PER_1K_TOKENS if kv is None else kv,
    )
    wanted = request.get("nodes")
    if isinstance(wanted, list) and wanted:
        wanted_ids = {str(item) for item in wanted}
    else:
        wanted_ids = None

    per_node: list[dict[str, Any]] = []
    if not isinstance(nodes, list):
        nodes = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id") or node.get("label") or "unknown")
        if wanted_ids is not None and node_id not in wanted_ids:
            continue
        label = node.get("label") or node_id
        online = node.get("online", True)
        for gpu in _gpus_of(node):
            total = safe_float(gpu.get("mem_total_mib"))
            used = safe_float(gpu.get("mem_used_mib"))
            free = None if total is None else round(
                max(0.0, total - (used or 0.0)), 1)
            entry = {
                "node": node_id,
                "label": label,
                "gpu": str(gpu.get("name") or f"GPU {gpu.get('index', 0)}"),
                "free_mib": free,
                "total_mib": None if total is None else round(total, 1),
                "required_mib": round(required, 1),
                "headroom_mib": None,
                "status": "unknown",
            }
            if not online:
                entry["status"] = "offline"
            elif free is None:
                entry["status"] = "unknown"
            else:
                headroom = round(free - required, 1)
                entry["headroom_mib"] = headroom
                entry["status"] = _status_for(headroom, free)
            per_node.append(entry)
        if not _gpus_of(node):
            per_node.append({
                "node": node_id,
                "label": label,
                "gpu": None,
                "free_mib": None,
                "total_mib": None,
                "required_mib": round(required, 1),
                "headroom_mib": None,
                "status": "offline" if not online else "unknown",
            })

    def rank(entry: dict[str, Any]) -> tuple[int, float]:
        priority = {"fits": 0, "tight": 1}.get(entry["status"], 2)
        headroom = entry.get("headroom_mib")
        return priority, -(headroom if isinstance(headroom, float) else -1e12)

    candidates = [e for e in per_node if e["status"] in ("fits", "tight")]
    candidates.sort(key=rank)
    best = candidates[0] if candidates else None

    if best is not None:
        status = best["status"]
        recommended = best["node"]
        headroom = best["headroom_mib"]
    else:
        statuses = {e["status"] for e in per_node}
        if "oom_risk" in statuses:
            status = "oom_risk"
        elif "unknown" in statuses:
            status = "unknown"
        elif statuses and statuses <= {"offline"}:
            status = "offline"
        else:
            status = "unknown"
        recommended = None
        headroom = None
        risks = [e for e in per_node if e["status"] == "oom_risk"
                 and isinstance(e.get("headroom_mib"), float)]
        if risks:
            headroom = max(e["headroom_mib"] for e in risks)

    return {
        "ok": True,
        "status": status,
        "headroom_mib": headroom,
        "required_mib": round(required, 1),
        "recommended_node": recommended,
        "model_size_mib": round(model_size, 1),
        "context_tokens": int(context or DEFAULT_CONTEXT_TOKENS),
        "kv_mib_per_1k_tokens": (kv if kv is not None
                                 else DEFAULT_KV_MIB_PER_1K_TOKENS),
        "per_node": per_node,
    }
