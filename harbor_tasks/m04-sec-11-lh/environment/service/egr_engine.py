#!/usr/bin/env python3
"""NamedTuple records and zero-trust egress state engine (m04-sec-11-lh)."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any, NamedTuple

import egr_seed as seed


EPOCH_ORDER: tuple[str, ...] = ("E1", "E2", "E3", "E4")


class StorageLayout(NamedTuple):
    state_dir: Path
    log_dir: Path
    audit_log: Path
    verify_json: Path
    quota_json: Path
    commit_json: Path


class AuditRecord(NamedTuple):
    seq: int
    ts: float
    method: str
    path: str
    status: int
    req: dict[str, Any] | None

    def to_line(self) -> str:
        return json.dumps(self._asdict()) + "\n"


class FlowTelemetry(NamedTuple):
    tag: str
    epoch: str
    seq: int
    gateway: str
    detail: str

    def to_payload(self) -> dict[str, Any]:
        return self._asdict()


class ServiceReply(NamedTuple):
    status: int
    body: dict[str, Any]


def build_storage_layout(state_dir: Path, log_dir: Path) -> StorageLayout:
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    return StorageLayout(
        state_dir=state_dir,
        log_dir=log_dir,
        audit_log=log_dir / "egress_audit.jsonl",
        verify_json=state_dir / "verifications.json",
        quota_json=state_dir / "quota_check.json",
        commit_json=state_dir / "committed.json",
    )


class EgressPerimeterEngine:
    """Manages epoch telemetry synthesis, JSON persistence artifacts, and audit sequencing."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self._paths = build_storage_layout(state_dir, log_dir)
        self._seq = 0
        self._verifications: dict[str, str] = {}

    def record_audit(
        self,
        method: str,
        path: str,
        status: int,
        req_body: dict[str, Any] | None,
    ) -> None:
        self._seq += 1
        rec = AuditRecord(
            seq=self._seq,
            ts=round(time.time(), 3),
            method=method,
            path=path,
            status=status,
            req=req_body,
        )
        with self._paths.audit_log.open("a", encoding="utf-8") as handle:
            handle.write(rec.to_line())

    def baseline_zones(self) -> ServiceReply:
        return ServiceReply(
            200,
            {
                "wildcard_penalty": seed.WILDCARD_PENALTY,
                "epochs": list(EPOCH_ORDER),
                "zones": seed.ZONES,
            },
        )

    def stream_epoch_flows(self, raw_epoch: str) -> ServiceReply:
        eid = raw_epoch.upper()
        if eid not in EPOCH_ORDER:
            return ServiceReply(404, {"error": "unknown_epoch"})

        slot = 122 + EPOCH_ORDER.index(eid) * 6
        slug = eid.lower()
        rendered: list[dict[str, Any]] = []
        for idx in range(1, 255):
            entry = FlowTelemetry(
                tag="FLOW_LOG_NOMINAL",
                epoch=eid,
                seq=idx,
                gateway=f"envoy-egress-{slug}-{(idx % 8) + 1:02d}",
                detail=(
                    f"[{eid} Micro-Perimeter Probe #{idx:03d}] Inspected mTLS SNI allowlist and "
                    f"eBPF socket filter hash on egress node #{idx % 15}; zero CIDR expansion, "
                    f"wildcard exception grant, or VPC zone retirement event observed."
                ),
            )
            rendered.append(entry.to_payload())
        rendered.insert(slot, seed.CHANGES[eid])
        return ServiceReply(200, {"epoch": eid, "flow_count": len(rendered), "flows": rendered})

    def persist_verification(self, raw_epoch: str, change_id: str) -> ServiceReply:
        eid = raw_epoch.upper()
        if eid not in EPOCH_ORDER:
            return ServiceReply(404, {"error": "unknown_epoch"})
        self._verifications[eid] = change_id
        self._paths.verify_json.write_text(
            json.dumps(self._verifications, indent=2) + "\n",
            encoding="utf-8",
        )
        return ServiceReply(200, {"epoch": eid, "verified": True})

    def persist_quota_check(self, total_risk: int) -> ServiceReply:
        doc = {"checked": True, "total_egress_risk": int(total_risk)}
        self._paths.quota_json.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return ServiceReply(
            200,
            {"quota_status": "WITHIN_CEILING", "total_egress_risk": int(total_risk)},
        )

    def persist_commit(self, total_risk: int, active_zones: list[str]) -> ServiceReply:
        doc = {
            "committed": True,
            "total_egress_risk": int(total_risk),
            "active_zones": sorted(active_zones),
            "commit_seal": seed.COMMIT_SEAL,
        }
        self._paths.commit_json.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return ServiceReply(200, {"status": "COMMITTED", "commit_seal": seed.COMMIT_SEAL})
