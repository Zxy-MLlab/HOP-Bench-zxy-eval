"""State repository and epoch stream synthesis for m04-sec-20-fyzev."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import fw_seed

EPOCH_ORDER: tuple[str, ...] = ("E1", "E2", "E3", "E4")
_EPOCH_INDEX: dict[str, int] = {name: pos for pos, name in enumerate(EPOCH_ORDER)}


class FwStreamRepository:
    """File-backed persistence for firewall audit artifacts and JSONL telemetry."""

    def __init__(self, state_root: Path, log_root: Path) -> None:
        self._state_root = state_root
        self._log_root = log_root
        self._audit_path = log_root / "fw_audit.jsonl"
        self._verified_map: dict[str, str] = {}
        self._event_counter = 0
        state_root.mkdir(parents=True, exist_ok=True)
        log_root.mkdir(parents=True, exist_ok=True)

    def _dump_state_json(self, filename: str, document: dict[str, Any]) -> None:
        target = self._state_root / filename
        serialized = json.dumps(document, indent=2) + "\n"
        target.write_text(serialized, encoding="utf-8")

    def append_audit(
        self,
        verb: str,
        route: str,
        code: int,
        req_payload: dict[str, Any] | None,
    ) -> None:
        self._event_counter += 1
        entry = {
            "seq": self._event_counter,
            "ts": round(time.time(), 3),
            "method": verb,
            "path": route,
            "status": code,
            "req": req_payload,
        }
        with self._audit_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry) + "\n")

    def record_epoch_verification(self, epoch_id: str, amendment_id: str) -> None:
        self._verified_map[epoch_id] = amendment_id
        self._dump_state_json("epoch_verifications.json", self._verified_map)

    def record_evaluation(self, shadow_risk: int) -> None:
        self._dump_state_json(
            "evaluation.json",
            {"evaluated": True, "total_shadow_risk": int(shadow_risk)},
        )

    def record_policy_gate(self, active: list[str], retired: list[str]) -> None:
        self._dump_state_json(
            "policy_gate.json",
            {
                "gate_passed": True,
                "active_firewalls": sorted(active),
                "decommissioned_firewalls": sorted(retired),
            },
        )

    def record_ledger_seal(self, shadow_risk: int) -> None:
        self._dump_state_json(
            "ledger_seal.json",
            {
                "sealed": True,
                "total_shadow_risk": int(shadow_risk),
                "ledger_seal": fw_seed.LEDGER_SEAL,
            },
        )


def synthesize_epoch_bundle(epoch_id: str) -> dict[str, Any]:
    """Build the full shadow-audit hit batch with embedded binding amendment."""
    slot = _EPOCH_INDEX[epoch_id]
    lower_tag = epoch_id.lower()
    nominal_hits: list[dict[str, Any]] = []
    seq = 1
    while seq <= 260:
        nominal_hits.append(
            {
                "tag": "RULE_HIT_NOMINAL",
                "epoch": epoch_id,
                "seq": seq,
                "appliance": f"panos-fw-{lower_tag}-{(seq % 8) + 1:02d}",
                "detail": (
                    f"[{epoch_id} Firewall Shadow-Audit Sample #{seq:03d}] Matched pinned stateful L4/L7 "
                    f"rule table #{seq % 19} with clean deny-by-default tail; zero shadow-rule prune, "
                    f"ANY/ANY fallback hit, zone-weight promotion, or appliance retirement detected."
                ),
            }
        )
        seq += 1
    nominal_hits.insert(120 + slot * 7, fw_seed.AMENDMENTS[epoch_id])
    return {"epoch": epoch_id, "hit_count": len(nominal_hits), "hits": nominal_hits}
