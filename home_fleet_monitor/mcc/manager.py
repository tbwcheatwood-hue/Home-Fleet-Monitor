"""Model Control Center manager: live inventory cards + VRAM-fit delegation.

The manager never starts, loads or unloads anything by itself. Backend adapters
(``mcc.backends.*``) do that, and only against explicitly configured local or
LAN URLs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..collectors.base import safe_float
from .fit import evaluate_fit

#: A GPU with less free VRAM than this is marked "not usable" for a load.
USABLE_FREE_MIB = 2048.0


def _gpus_of(node: dict[str, Any]) -> list[dict[str, Any]]:
    snapshot = node.get("snapshot") if isinstance(node, dict) else None
    gpus = snapshot.get("gpus") if isinstance(snapshot, dict) else None
    if gpus is None and isinstance(node, dict):
        gpus = node.get("gpus")
    return [g for g in gpus if isinstance(g, dict)] if isinstance(gpus, list) else []


class MccManager:
    """Fleet-wide VRAM picture and fit checks."""

    def __init__(self, nodes_provider: Callable[[], list[dict[str, Any]]],
                 history: Any = None) -> None:
        self._nodes_provider = nodes_provider
        self.history = history

    # -- data ----------------------------------------------------------
    def nodes(self) -> list[dict[str, Any]]:
        try:
            nodes = self._nodes_provider() or []
        except Exception:
            return []
        return [n for n in nodes if isinstance(n, dict)]

    # -- API -----------------------------------------------------------
    def cards(self) -> list[dict[str, Any]]:
        cards: list[dict[str, Any]] = []
        for node in self.nodes():
            node_id = str(node.get("id") or "unknown")
            online = bool(node.get("online", True))
            for gpu in _gpus_of(node):
                total = safe_float(gpu.get("mem_total_mib"))
                used = safe_float(gpu.get("mem_used_mib"))
                free = None if total is None else round(max(0.0, total - (used or 0.0)), 1)
                if not online:
                    note = "node offline"
                elif free is None:
                    note = "VRAM not reported by this driver"
                elif free < USABLE_FREE_MIB:
                    note = "too little free VRAM for a typical 7B model"
                else:
                    note = "ready for a load estimate"
                cards.append({
                    "node": node_id,
                    "label": node.get("label") or node_id,
                    "online": online,
                    "gpu": str(gpu.get("name") or f"GPU {gpu.get('index', 0)}"),
                    "gpu_index": gpu.get("index"),
                    "free_mib": free,
                    "total_mib": None if total is None else round(total, 1),
                    "used_mib": None if used is None else round(used, 1),
                    "usable": bool(online and free is not None
                                   and free >= USABLE_FREE_MIB),
                    "note": note,
                })
        cards.sort(key=lambda c: (not c["usable"],
                                  -(c["free_mib"] or 0.0)))
        return cards

    def evaluate(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise ValueError("fit request must be an object")
        return evaluate_fit(request, self.nodes())

    def strip(self) -> dict[str, Any]:
        """Compact node comparison used by the MCC strip in the cockpit."""
        cards = self.cards()
        return {
            "ok": True,
            "nodes": [{key: card[key] for key in
                       ("node", "label", "online", "gpu", "free_mib",
                        "total_mib", "usable", "note")}
                      for card in cards],
            "usable_count": sum(1 for card in cards if card["usable"]),
        }
