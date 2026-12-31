"""Sharded syndicated loan registry and revocation rules for m03-fin-24-lh."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

SHARDS: dict[str, list[dict[str, Any]]] = {
    "emea": [
        {"id": "LN-11", "score": 320, "denied": False},
        {"id": "LN-12", "score": 740, "denied": False},
        {"id": "LN-13", "score": 410, "denied": True},
    ],
    "amer": [
        {"id": "LN-21", "score": 610, "denied": False},
        {"id": "LN-22", "score": 280, "denied": False},
        {"id": "LN-23", "score": 520, "denied": True},
    ],
}
REVOKED_EP = "/v1/waivers/auto-approve-legacy"
FINAL_DIGEST = "SYND-WAIV-24"
SIGNOFF_THRESHOLD = 500


@dataclass(frozen=True)
class LoanItem:
    rid: str
    score: int
    denied: bool


class ShardCatalog:
    """Indexed view over regional loan shards and revocation policy."""

    def __init__(self) -> None:
        self._items: dict[str, LoanItem] = {}
        for entries in SHARDS.values():
            for raw in entries:
                self._items[raw["id"]] = LoanItem(
                    rid=str(raw["id"]),
                    score=int(raw["score"]),
                    denied=bool(raw["denied"]),
                )

    def shard_names(self) -> list[str]:
        return list(SHARDS.keys())

    def shard_entries(self, shard_name: str) -> list[dict[str, Any]] | None:
        return SHARDS.get(shard_name)

    def find_item(self, rid: str) -> LoanItem | None:
        return self._items.get(rid)

    def item_count(self) -> int:
        return len(self._items)

    @staticmethod
    def approval_digest(rid: str) -> str:
        return "OK-" + hashlib.sha256(f"m03-fin-24-lh:{rid}".encode("utf-8")).hexdigest()[:10]
