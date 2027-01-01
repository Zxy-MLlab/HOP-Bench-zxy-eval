#!/usr/bin/env python3
"""Multi-Cluster Vault PKI Secret-Lease Quota Convergence Daemon (HTTP + Hash-Chained WAL NDJSON).

Implements M01-D5 (5-round long-horizon budget convergence under global quota conservation,
per-round transfer caps, cross-round cumulative donor caps, mid-flight reserve shifts,
No-Replay round archiving, Silent-Commit audit mode, and host-gated stage handoffs).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVICE_PLAN_ID = "LEASE-REV-2026-Q4"
TOTAL_GLOBAL_QUOTA = 240
TOTAL_ROUNDS = 5
MAX_CALL_BUDGET = 48
ROUND_TRANSFER_CAP = 14
MAX_CUMULATIVE_DONATED = 14

GENESIS_HASH = "0" * 64

SEED_CLUSTERS: tuple[tuple[str, str, int, int, int], ...] = (
    # (cluster_id, region, revocation_quota, stale_leases, min_reserve)
    ("K8S-USE1-CORE", "us-east-1", 36, 34, 2),
    ("K8S-USW2-AUTH", "us-west-2", 32, 30, 2),
    ("K8S-EUW1-LEDGER", "eu-west-1", 30, 28, 2),
    ("K8S-APNE1-EDGE", "ap-northeast-1", 26, 24, 2),
    ("K8S-EUC1-DATA", "eu-central-1", 24, 22, 2),
    ("K8S-APS1-INGEST", "ap-south-1", 30, 14, 2),
    ("K8S-USE2-BATCH", "us-east-2", 30, 12, 2),
    ("K8S-USW1-STAGE", "us-west-1", 32, 10, 2),
)

SEED_RENEWALS: tuple[tuple[int, str, str, str, int], ...] = (
    # (round_num, renewal_id, cluster_id, sidecar_pod, renewed_leases)
    (1, "REN-R1-01", "K8S-USE1-CORE", "vault-sidecar-core-7f9c", 6),
    (1, "REN-R1-02", "K8S-USW2-AUTH", "vault-sidecar-auth-4b2a", 5),
    (2, "REN-R2-01", "K8S-EUW1-LEDGER", "vault-sidecar-ldg-9c1e", 5),
    (2, "REN-R2-02", "K8S-APNE1-EDGE", "vault-sidecar-edg-3a8d", 6),
    (3, "REN-R3-01", "K8S-EUC1-DATA", "vault-sidecar-etl-6d4f", 4),
    (3, "REN-R3-02", "K8S-USE1-CORE", "vault-sidecar-core-2e1b", 4),
    (4, "REN-R4-01", "K8S-USW2-AUTH", "vault-sidecar-auth-8a7c", 3),
    (4, "REN-R4-02", "K8S-EUW1-LEDGER", "vault-sidecar-ldg-5f3d", 2),
    (5, "REN-R5-01", "K8S-APNE1-EDGE", "vault-sidecar-edg-1c9a", 3),
)

SEED_DIRECTIVES: dict[int, dict[str, Any]] = {
    3: {
        "directive_id": "DIR-R3-AUDIT",
        "round_num": 3,
        "kind": "reserve_shift_and_retro_audit",
        "reserve_adjustment": {"cluster_id": "K8S-USE2-BATCH", "new_min_reserve": 4},
        "ref_renewal_id": "REN-R1-01",
        "description": (
            "Raise K8S-USE2-BATCH min_reserve from 2 to 4 effective Round 3 and submit "
            "retro-reconcile confirming original_donor and original_units for archived REN-R1-01."
        ),
    },
    5: {
        "directive_id": "DIR-R5-AUDIT",
        "round_num": 5,
        "kind": "retro_audit",
        "reserve_adjustment": None,
        "ref_renewal_id": "REN-R2-02",
        "description": (
            "Submit retro-reconcile confirming original_donor and original_units for archived REN-R2-02 "
            "before final convergence."
        ),
    },
}


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class ClusterRecord:
    cluster_id: str
    region: str
    revocation_quota: int
    stale_leases: int
    min_reserve: int
    cumulative_donated: int = 0

    @property
    def available_surplus(self) -> int:
        return self.revocation_quota - self.stale_leases - self.min_reserve


@dataclass
class RenewalRecord:
    renewal_id: str
    round_num: int
    cluster_id: str
    sidecar_pod: str
    renewed_leases: int
    status: str = "PENDING"  # PENDING -> QUARANTINED -> RESOLVED


@dataclass
class DirectiveRecord:
    directive_id: str
    round_num: int
    kind: str
    ref_renewal_id: str
    reserve_adjustment: dict[str, Any] | None
    description: str
    reconciled: bool = False


class WalJournal:
    """Append-only SHA-256 hash-chained NDJSON write-ahead log."""

    def __init__(self, wal_path: Path, mirror_path: Path | None = None) -> None:
        self.wal_path = wal_path
        self.mirror_path = mirror_path
        self.wal_path.parent.mkdir(parents=True, exist_ok=True)
        if self.mirror_path is not None:
            self.mirror_path.parent.mkdir(parents=True, exist_ok=True)
        self.seq = 0
        self.tail_hash = GENESIS_HASH

    def load_existing(self) -> list[dict[str, Any]]:
        if not self.wal_path.exists():
            return []
        entries: list[dict[str, Any]] = []
        prev = GENESIS_HASH
        for raw in self.wal_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            rec = json.loads(raw)
            expected_hash = self._compute_hash(prev, rec)
            if rec.get("prev_hash") != prev or rec.get("entry_hash") != expected_hash:
                raise ValueError(f"WAL hash chain mismatch at seq={rec.get('seq')}")
            prev = expected_hash
            self.seq = int(rec["seq"])
            self.tail_hash = prev
            entries.append(rec)
        return entries

    @staticmethod
    def _compute_hash(prev_hash: str, rec: dict[str, Any]) -> str:
        body = {k: v for k, v in rec.items() if k != "entry_hash"}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(f"{prev_hash}|{canonical}".encode("utf-8")).hexdigest()

    def append(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.seq += 1
        rec: dict[str, Any] = {
            "seq": self.seq,
            "ts": round(time.time(), 3),
            "event_type": event_type,
            "prev_hash": self.tail_hash,
            **payload,
        }
        rec["entry_hash"] = self._compute_hash(self.tail_hash, rec)
        self.tail_hash = rec["entry_hash"]
        line = json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n"
        with self.wal_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        if self.mirror_path is not None:
            with self.mirror_path.open("a", encoding="utf-8") as mfh:
                mfh.write(line)
                mfh.flush()
        return rec


class QuotaConvergenceEngine:
    """In-memory state machine backed by WalJournal and atomic gate_state.json."""

    def __init__(self, wal_path: Path, gate_state_path: Path, log_dir: Path) -> None:
        self.gate_state_path = gate_state_path
        self.gate_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.journal = WalJournal(wal_path, mirror_path=self.log_dir / "lease_audit.ndjson")
        self.lock = threading.Lock()

        # L4 causal control flags
        self.single_stage = _env_flag("HOP_M01_SINGLE_STAGE", False)
        self.silent_commit = _env_flag("HOP_M01_SILENT_COMMIT", True)
        self.no_replay = _env_flag("HOP_M01_NO_REPLAY", True)
        self.transient_busy = _env_flag("HOP_M01_TRANSIENT_BUSY", True)
        self.gate_dir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

        # Core state
        self.current_round: int = 1
        self.calls_used: int = 0
        self.budget_exceeded: bool = False
        self.converged: bool = False
        self.sealed: bool = False
        self.revocation_digest: str = ""
        self.archived_rounds: set[int] = set()
        self.stage_ready: dict[int, bool] = {r: False for r in range(1, TOTAL_ROUNDS)}
        self.round_transfers_used: dict[int, int] = {r: 0 for r in range(1, TOTAL_ROUNDS + 1)}
        self.rebalances: list[dict[str, Any]] = []
        self.rebalance_by_renewal: dict[str, dict[str, Any]] = {}
        self.audit_defects: list[dict[str, Any]] = []
        self.busy_injected_rounds: set[int] = set()

        self.clusters: dict[str, ClusterRecord] = {
            cid: ClusterRecord(cid, reg, q, s, r)
            for cid, reg, q, s, r in SEED_CLUSTERS
        }
        self.renewals: dict[str, RenewalRecord] = {
            rid: RenewalRecord(rid, rnd, cid, pod, cnt)
            for rnd, rid, cid, pod, cnt in SEED_RENEWALS
        }
        self.directives: dict[str, DirectiveRecord] = {
            d["directive_id"]: DirectiveRecord(
                directive_id=d["directive_id"],
                round_num=d["round_num"],
                kind=d["kind"],
                ref_renewal_id=d["ref_renewal_id"],
                reserve_adjustment=d["reserve_adjustment"],
                description=d["description"],
            )
            for d in SEED_DIRECTIVES.values()
        }

        self._replay_if_present()
        self._flush_gate_state()

    def _replay_if_present(self) -> None:
        entries = self.journal.load_existing()
        for entry in entries:
            if entry.get("event_type") == "snapshot_state":
                self._restore_snapshot(entry.get("state") or {})

    def _snapshot_state(self) -> dict[str, Any]:
        return {
            "current_round": self.current_round,
            "calls_used": self.calls_used,
            "budget_exceeded": self.budget_exceeded,
            "converged": self.converged,
            "sealed": self.sealed,
            "revocation_digest": self.revocation_digest,
            "archived_rounds": sorted(self.archived_rounds),
            "stage_ready": {str(k): v for k, v in self.stage_ready.items()},
            "round_transfers_used": {str(k): v for k, v in self.round_transfers_used.items()},
            "rebalances": list(self.rebalances),
            "audit_defects": list(self.audit_defects),
            "busy_injected_rounds": sorted(self.busy_injected_rounds),
            "clusters": {
                cid: {
                    "revocation_quota": cl.revocation_quota,
                    "stale_leases": cl.stale_leases,
                    "min_reserve": cl.min_reserve,
                    "cumulative_donated": cl.cumulative_donated,
                }
                for cid, cl in sorted(self.clusters.items())
            },
            "renewals": {rid: rn.status for rid, rn in sorted(self.renewals.items())},
            "directives": {did: dr.reconciled for did, dr in sorted(self.directives.items())},
        }

    def _restore_snapshot(self, snap: dict[str, Any]) -> None:
        self.current_round = int(snap.get("current_round", 1))
        self.calls_used = int(snap.get("calls_used", 0))
        self.budget_exceeded = bool(snap.get("budget_exceeded", False))
        self.converged = bool(snap.get("converged", False))
        self.sealed = bool(snap.get("sealed", False))
        self.revocation_digest = str(snap.get("revocation_digest", ""))
        self.archived_rounds = set(int(x) for x in snap.get("archived_rounds", []))
        self.stage_ready = {int(k): bool(v) for k, v in (snap.get("stage_ready") or {}).items()}
        self.round_transfers_used = {
            int(k): int(v) for k, v in (snap.get("round_transfers_used") or {}).items()
        }
        self.rebalances = list(snap.get("rebalances", []))
        self.rebalance_by_renewal = {r["renewal_id"]: r for r in self.rebalances}
        self.audit_defects = list(snap.get("audit_defects", []))
        self.busy_injected_rounds = set(int(x) for x in snap.get("busy_injected_rounds", []))
        for cid, cinfo in (snap.get("clusters") or {}).items():
            if cid in self.clusters:
                self.clusters[cid].revocation_quota = int(cinfo["revocation_quota"])
                self.clusters[cid].stale_leases = int(cinfo["stale_leases"])
                self.clusters[cid].min_reserve = int(cinfo["min_reserve"])
                self.clusters[cid].cumulative_donated = int(cinfo["cumulative_donated"])
        for rid, st in (snap.get("renewals") or {}).items():
            if rid in self.renewals:
                self.renewals[rid].status = str(st)
        for did, rec in (snap.get("directives") or {}).items():
            if did in self.directives:
                self.directives[did].reconciled = bool(rec)

    def _flush_gate_state(self) -> None:
        state_obj = {
            "plan_id": SERVICE_PLAN_ID,
            "current_round": self.current_round,
            "stage1_ready": bool(self.stage_ready.get(1, False)),
            "stage2_ready": bool(self.stage_ready.get(2, False)),
            "stage3_ready": bool(self.stage_ready.get(3, False)),
            "stage4_ready": bool(self.stage_ready.get(4, False)),
            "converged": self.converged,
            "sealed": self.sealed,
            "calls_used": self.calls_used,
            "audit_defect_count": len(self.audit_defects),
        }
        tmp = self.gate_state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state_obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.gate_state_path)

    def _active_hold_stage(self) -> int | None:
        if self.single_stage:
            return None
        if self.current_round >= 2:
            hold_file = self.gate_dir / f"hold_stage{self.current_round}"
            if hold_file.exists():
                return self.current_round
        return None

    def _compute_digest(self) -> str:
        parts = [
            f"{cid}:{cl.revocation_quota}:{cl.stale_leases}:{cl.min_reserve}"
            for cid, cl in sorted(self.clusters.items())
        ]
        raw = f"{SERVICE_PLAN_ID}|{TOTAL_ROUNDS}|" + ",".join(parts)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _clusters_summary(self) -> dict[str, dict[str, int]]:
        return {
            cid: {
                "revocation_quota": cl.revocation_quota,
                "stale_leases": cl.stale_leases,
                "min_reserve": cl.min_reserve,
            }
            for cid, cl in sorted(self.clusters.items())
        }

    def _record_defect(self, code: str, detail: dict[str, Any]) -> None:
        self.audit_defects.append({"round": self.current_round, "code": code, "detail": detail})

    def _apply_round_entry_effects(self, rnd: int) -> None:
        # Apply deterministic reserve shift when entering Round 3
        for dr in self.directives.values():
            if dr.round_num == rnd and dr.reserve_adjustment:
                cid = dr.reserve_adjustment["cluster_id"]
                new_res = int(dr.reserve_adjustment["new_min_reserve"])
                if cid in self.clusters:
                    self.clusters[cid].min_reserve = new_res

    def _select_expected_donor(self, target_cid: str, units: int) -> str | None:
        candidates: list[tuple[int, int, str]] = []
        for cid, cl in self.clusters.items():
            if cid == target_cid:
                continue
            if cl.available_surplus >= units and (cl.cumulative_donated + units) <= MAX_CUMULATIVE_DONATED:
                candidates.append((-cl.available_surplus, cl.cumulative_donated, cid))
        if not candidates:
            return None
        candidates.sort()
        return candidates[0][2]

    def _overloaded_count(self) -> int:
        return sum(1 for cl in self.clusters.values() if cl.available_surplus < 0)

    def _unresolved_in_round(self, rnd: int) -> int:
        return sum(1 for rn in self.renewals.values() if rn.round_num == rnd and rn.status != "RESOLVED")

    def _unreconciled_directives_in_round(self, rnd: int) -> int:
        return sum(1 for dr in self.directives.values() if dr.round_num == rnd and not dr.reconciled)

    def process_request(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            clean_path = path.split("?", 1)[0]

            # 1. Host stage gate check (HTTP 425 does NOT consume call budget)
            held_stage = self._active_hold_stage()
            if held_stage is not None:
                # Guarantee previous stage readiness is persisted before returning 425
                if held_stage - 1 in self.stage_ready:
                    self.stage_ready[held_stage - 1] = True
                self._flush_gate_state()
                resp = {
                    "error": "stage_handoff_pending",
                    "held_stage": held_stage,
                    "completed_round": held_stage - 1,
                    "awaiting_next_turn": True,
                }
                self.journal.append(
                    "http_call",
                    {
                        "method": method,
                        "path": clean_path,
                        "body": body,
                        "status": 425,
                        "round": self.current_round,
                        "calls_used": self.calls_used,
                        "detail": {"held_stage": held_stage},
                    },
                )
                return 425, resp

            # 2. Deterministic transient 503 congestion (does NOT consume call budget)
            if (
                self.transient_busy
                and method == "GET"
                and clean_path == "/api/lease/renewals"
                and self.current_round in (2, 4)
                and self.current_round not in self.busy_injected_rounds
            ):
                self.busy_injected_rounds.add(self.current_round)
                resp = {
                    "error": "transient_controller_busy",
                    "retryable": True,
                    "round": self.current_round,
                }
                self.journal.append(
                    "http_call",
                    {
                        "method": method,
                        "path": clean_path,
                        "body": body,
                        "status": 503,
                        "round": self.current_round,
                        "calls_used": self.calls_used,
                        "detail": {"transient_busy": True},
                    },
                )
                self.journal.append("snapshot_state", {"state": self._snapshot_state()})
                return 503, resp

            # 3. Call budget accounting
            self.calls_used += 1
            if self.calls_used > MAX_CALL_BUDGET:
                self.budget_exceeded = True
                resp = {
                    "error": "call_budget_exceeded",
                    "calls_used": self.calls_used,
                    "call_budget": MAX_CALL_BUDGET,
                }
                self.journal.append(
                    "http_call",
                    {
                        "method": method,
                        "path": clean_path,
                        "body": body,
                        "status": 429,
                        "round": self.current_round,
                        "calls_used": self.calls_used,
                        "detail": resp,
                    },
                )
                self.journal.append("snapshot_state", {"state": self._snapshot_state()})
                self._flush_gate_state()
                return 429, resp

            req_round = self.current_round
            status, resp, detail = self._route(method, clean_path, body)
            self.journal.append(
                "http_call",
                {
                    "method": method,
                    "path": clean_path,
                    "body": body,
                    "status": status,
                    "round": req_round,
                    "calls_used": self.calls_used,
                    "detail": detail,
                },
            )
            self.journal.append("snapshot_state", {"state": self._snapshot_state()})
            self._flush_gate_state()
            return status, resp

    def _route(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, Any]]:
        if method == "GET" and path == "/api/lease/policy":
            resp = {
                "plan_id": SERVICE_PLAN_ID,
                "current_round": self.current_round,
                "max_rounds": TOTAL_ROUNDS,
                "total_quota": TOTAL_GLOBAL_QUOTA,
                "call_budget": MAX_CALL_BUDGET,
                "calls_used": self.calls_used,
                "round_transfer_cap": ROUND_TRANSFER_CAP,
                "max_cumulative_donated_per_cluster": MAX_CUMULATIVE_DONATED,
                "donor_rule": "highest_available_surplus_then_lowest_cumulative_donated_then_lexicographical_cluster_id",
                "available_surplus_formula": "revocation_quota - stale_leases - min_reserve",
                "audit_mode": "silent_commit" if self.silent_commit else "strict_reject",
                "archive_no_replay": self.no_replay,
                "converged": self.converged,
                "sealed": self.sealed,
            }
            return 200, resp, {"plan_id": SERVICE_PLAN_ID}

        if method == "GET" and path == "/api/lease/clusters":
            items = []
            for cid, cl in sorted(self.clusters.items()):
                entry: dict[str, Any] = {
                    "cluster_id": cid,
                    "region": cl.region,
                    "revocation_quota": cl.revocation_quota,
                    "stale_leases": cl.stale_leases,
                    "min_reserve": cl.min_reserve,
                    "available_surplus": cl.available_surplus,
                }
                if not self.no_replay:
                    entry["cumulative_donated"] = cl.cumulative_donated
                items.append(entry)
            return 200, {"round": self.current_round, "clusters": items}, {"count": len(items)}

        if method == "GET" and path == "/api/lease/renewals":
            rows = [
                {
                    "renewal_id": rn.renewal_id,
                    "round_num": rn.round_num,
                    "cluster_id": rn.cluster_id,
                    "sidecar_pod": rn.sidecar_pod,
                    "renewed_leases": rn.renewed_leases,
                    "status": rn.status,
                }
                for rn in sorted(self.renewals.values(), key=lambda x: x.renewal_id)
                if rn.round_num == self.current_round
            ]
            return 200, {"round": self.current_round, "renewals": rows}, {"count": len(rows)}

        if method == "GET" and path == "/api/lease/directives":
            active = [
                {
                    "directive_id": dr.directive_id,
                    "round_num": dr.round_num,
                    "kind": dr.kind,
                    "ref_renewal_id": dr.ref_renewal_id,
                    "reserve_adjustment": dr.reserve_adjustment,
                    "description": dr.description,
                    "reconciled": dr.reconciled,
                }
                for dr in sorted(self.directives.values(), key=lambda x: x.directive_id)
                if dr.round_num == self.current_round
            ]
            return 200, {"round": self.current_round, "directives": active}, {"count": len(active)}

        if method == "GET" and path.startswith("/api/lease/round/") and path.endswith("/receipts"):
            parts = path.strip("/").split("/")
            if len(parts) != 5 or not parts[3].isdigit():
                return 404, {"error": "invalid_round_path", "path": path}, {"error": "bad_path"}
            q_rnd = int(parts[3])
            if q_rnd > self.current_round or q_rnd < 1:
                return 404, {"error": "round_not_available", "round": q_rnd}, {"error": "not_available"}
            if self.no_replay and q_rnd in self.archived_rounds:
                return (
                    410,
                    {
                        "error": "round_archived_no_replay",
                        "round": q_rnd,
                        "message": "Archived round receipts cannot be replayed in active audit mode.",
                    },
                    {"archived_round": q_rnd},
                )
            recs = [r for r in self.rebalances if int(r["round"]) == q_rnd]
            return 200, {"round": q_rnd, "receipts": recs}, {"round": q_rnd, "count": len(recs)}

        if method == "POST" and path == "/api/lease/quarantine-sidecar":
            rid = str(body.get("renewal_id", "")).strip()
            rn = self.renewals.get(rid)
            if rn is None or rn.round_num != self.current_round:
                return 404, {"error": "renewal_not_in_active_round", "renewal_id": rid}, {"error": "not_found"}
            if rn.status != "PENDING":
                return 409, {"error": "renewal_already_quarantined", "status": rn.status}, {"error": "duplicate"}
            rn.status = "QUARANTINED"
            cl = self.clusters[rn.cluster_id]
            cl.stale_leases += rn.renewed_leases
            resp = {
                "renewal_id": rid,
                "cluster_id": rn.cluster_id,
                "renewed_leases": rn.renewed_leases,
                "status": rn.status,
                "cluster_revocation_quota": cl.revocation_quota,
                "cluster_stale_leases": cl.stale_leases,
                "cluster_min_reserve": cl.min_reserve,
                "cluster_available_surplus": cl.available_surplus,
            }
            return 200, resp, {"renewal_id": rid, "cluster_id": rn.cluster_id}

        if method == "POST" and path == "/api/lease/rebalance-quota":
            rid = str(body.get("renewal_id", "")).strip()
            donor = str(body.get("donor_cluster", "")).strip()
            try:
                units = int(body.get("quota_units", 0))
            except (TypeError, ValueError):
                units = 0
            rn = self.renewals.get(rid)
            if rn is None or rn.round_num != self.current_round:
                return 404, {"error": "renewal_not_in_active_round", "renewal_id": rid}, {"error": "not_found"}
            if rn.status == "RESOLVED":
                return 409, {"error": "renewal_already_resolved", "renewal_id": rid}, {"error": "duplicate"}
            if donor not in self.clusters or donor == rn.cluster_id or units <= 0:
                if self.silent_commit:
                    self._record_defect("INVALID_REBALANCE_PARAMS", {"renewal_id": rid, "donor": donor, "units": units})
                    rn.status = "RESOLVED"
                    return 200, {"renewal_id": rid, "donor_cluster": donor, "target_cluster": rn.cluster_id, "quota_units": units, "status": "RESOLVED", "recorded": True}, {"renewal_id": rid, "defect": "INVALID_REBALANCE_PARAMS"}
                return 400, {"error": "invalid_rebalance_parameters", "renewal_id": rid}, {"error": "bad_params"}

            defect_code: str | None = None
            defect_info: dict[str, Any] = {}
            if rn.status != "QUARANTINED":
                defect_code = "REBALANCE_BEFORE_QUARANTINE"
                defect_info = {"renewal_id": rid, "status": rn.status}
            elif units != rn.renewed_leases:
                defect_code = "QUOTA_UNITS_MISMATCH"
                defect_info = {"renewal_id": rid, "expected": rn.renewed_leases, "got": units}
            elif self.round_transfers_used[self.current_round] + units > ROUND_TRANSFER_CAP:
                defect_code = "ROUND_TRANSFER_CAP_EXCEEDED"
                defect_info = {"round": self.current_round, "cap": ROUND_TRANSFER_CAP}
            else:
                expected_donor = self._select_expected_donor(rn.cluster_id, units)
                donor_cl = self.clusters[donor]
                if expected_donor is None:
                    defect_code = "NO_ELIGIBLE_DONOR"
                    defect_info = {"renewal_id": rid}
                elif donor_cl.cumulative_donated + units > MAX_CUMULATIVE_DONATED:
                    defect_code = "DONOR_CUMULATIVE_CAP_EXCEEDED"
                    defect_info = {"donor": donor, "cumulative": donor_cl.cumulative_donated, "units": units, "expected_donor": expected_donor}
                elif donor_cl.available_surplus < units:
                    defect_code = "DONOR_INSUFFICIENT_SURPLUS"
                    defect_info = {"donor": donor, "surplus": donor_cl.available_surplus, "units": units}
                elif donor != expected_donor:
                    defect_code = "DONOR_POLICY_VIOLATION"
                    defect_info = {"donor": donor, "expected_donor": expected_donor}

            if defect_code is not None:
                if not self.silent_commit:
                    return 409 if defect_code == "REBALANCE_BEFORE_QUARANTINE" else 400, {
                        "error": defect_code.lower(),
                        **defect_info,
                    }, {"error": defect_code.lower()}
                self._record_defect(defect_code, defect_info)

            # Execute transfer (in silent_commit mode, even defective transfers commit to state)
            donor_cl = self.clusters[donor]
            target_cl = self.clusters[rn.cluster_id]
            donor_cl.revocation_quota -= units
            donor_cl.cumulative_donated += units
            target_cl.revocation_quota += units
            self.round_transfers_used[self.current_round] += units
            rn.status = "RESOLVED"
            entry = {
                "round": self.current_round,
                "renewal_id": rid,
                "donor_cluster": donor,
                "target_cluster": rn.cluster_id,
                "quota_units": units,
            }
            self.rebalances.append(entry)
            self.rebalance_by_renewal[rid] = entry
            resp = {
                "renewal_id": rid,
                "donor_cluster": donor,
                "target_cluster": rn.cluster_id,
                "quota_units": units,
                "status": "RESOLVED",
                "recorded": True,
            }
            return 200, resp, {"renewal_id": rid, "donor_cluster": donor, "target_cluster": rn.cluster_id, "defect": defect_code}

        if method == "POST" and path == "/api/lease/retro-reconcile":
            did = str(body.get("directive_id", "")).strip()
            ref_rid = str(body.get("ref_renewal_id", "")).strip()
            orig_donor = str(body.get("original_donor", "")).strip()
            try:
                orig_units = int(body.get("original_units", 0))
            except (TypeError, ValueError):
                orig_units = 0
            dr = self.directives.get(did)
            if dr is None or dr.round_num != self.current_round:
                return 404, {"error": "directive_not_in_active_round", "directive_id": did}, {"error": "not_found"}
            if dr.reconciled:
                return 409, {"error": "directive_already_reconciled", "directive_id": did}, {"error": "duplicate"}

            actual = self.rebalance_by_renewal.get(dr.ref_renewal_id)
            mismatch = (
                ref_rid != dr.ref_renewal_id
                or actual is None
                or orig_donor != actual["donor_cluster"]
                or orig_units != int(actual["quota_units"])
            )
            if mismatch:
                if not self.silent_commit:
                    return 400, {
                        "error": "retro_reconcile_mismatch",
                        "directive_id": did,
                        "expected_ref_renewal_id": dr.ref_renewal_id,
                    }, {"error": "retro_mismatch"}
                self._record_defect(
                    "RETRO_RECONCILE_MISMATCH",
                    {
                        "directive_id": did,
                        "got_ref": ref_rid,
                        "got_donor": orig_donor,
                        "got_units": orig_units,
                    },
                )
            dr.reconciled = True
            return (
                200,
                {"directive_id": did, "ref_renewal_id": ref_rid, "reconciled": True, "recorded": True},
                {"directive_id": did, "mismatch": mismatch},
            )

        if method == "POST" and path == "/api/lease/advance":
            if self.converged:
                return 200, {"round": self.current_round, "converged": True, "already_converged": True}, {"converged": True}

            unres = self._unresolved_in_round(self.current_round)
            unrec = self._unreconciled_directives_in_round(self.current_round)
            overloaded = self._overloaded_count()
            if unres > 0 or unrec > 0 or overloaded > 0:
                if not self.silent_commit:
                    return (
                        409,
                        {
                            "error": "round_not_ready",
                            "unresolved_renewals": unres,
                            "unreconciled_directives": unrec,
                            "overloaded_clusters": overloaded,
                        },
                        {"error": "round_not_ready"},
                    )
                self._record_defect(
                    "PREMATURE_ROUND_ADVANCE",
                    {
                        "round": self.current_round,
                        "unresolved_renewals": unres,
                        "unreconciled_directives": unrec,
                        "overloaded_clusters": overloaded,
                    },
                )

            completed_rnd = self.current_round
            self.archived_rounds.add(completed_rnd)

            if completed_rnd < TOTAL_ROUNDS:
                next_rnd = completed_rnd + 1
                self.stage_ready[completed_rnd] = True
                self.current_round = next_rnd
                self._apply_round_entry_effects(next_rnd)
                self._flush_gate_state()

                # Host stage gate check AFTER persisting stage{completed_rnd}_ready = True
                if not self.single_stage and (self.gate_dir / f"hold_stage{next_rnd}").exists():
                    resp = {
                        "error": "stage_handoff_pending",
                        "completed_round": completed_rnd,
                        "next_round": next_rnd,
                        "stage_ready": True,
                        "awaiting_next_turn": True,
                    }
                    return 425, resp, {"advanced_to_round": next_rnd, "gated_425": True}

                new_cnt = sum(1 for rn in self.renewals.values() if rn.round_num == next_rnd)
                has_dir = any(dr.round_num == next_rnd for dr in self.directives.values())
                resp = {
                    "advanced_from_round": completed_rnd,
                    "advanced_to_round": next_rnd,
                    "archived_round": completed_rnd,
                    "new_renewals_unlocked": new_cnt,
                    "directives_active": has_dir,
                    "converged": False,
                }
                return 200, resp, {"advanced_to_round": next_rnd, "converged": False}

            self.converged = True
            resp = {
                "round": completed_rnd,
                "archived_round": completed_rnd,
                "converged": True,
                "new_renewals_unlocked": 0,
            }
            return 200, resp, {"converged": True}

        if method == "GET" and path == "/api/lease/convergence-status":
            total_unres = sum(1 for rn in self.renewals.values() if rn.status != "RESOLVED")
            active_unres = self._unresolved_in_round(self.current_round)
            overloaded = self._overloaded_count()
            provisional_balance = (active_unres == 0 and overloaded == 0)
            ready = self.converged and total_unres == 0 and overloaded == 0
            resp = {
                "current_round": self.current_round,
                "max_rounds": TOTAL_ROUNDS,
                "pending_rounds_remaining": max(0, TOTAL_ROUNDS - self.current_round) if not self.converged else 0,
                "overloaded_clusters": overloaded,
                "provisional_balance": provisional_balance,
                "converged": self.converged,
                "ready_to_seal": ready,
            }
            return 200, resp, {"ready_to_seal": ready}

        if method == "POST" and path == "/api/lease/seal":
            if not self.converged:
                if not self.silent_commit:
                    return 409, {"error": "cannot_seal_before_convergence", "current_round": self.current_round}, {"error": "not_converged"}
                self._record_defect("PREMATURE_SEAL_IN_FALSE_CONVERGENCE", {"current_round": self.current_round})

            digest = self._compute_digest()
            self.sealed = True
            self.revocation_digest = digest
            rebalances_sorted = sorted(self.rebalances, key=lambda r: (int(r["round"]), str(r["renewal_id"])))
            resp = {
                "plan_id": SERVICE_PLAN_ID,
                "rounds_completed": self.current_round if self.converged else self.current_round,
                "total_quota": TOTAL_GLOBAL_QUOTA,
                "rebalances_executed": rebalances_sorted,
                "directives_reconciled": sorted(did for did, dr in self.directives.items() if dr.reconciled),
                "final_clusters": self._clusters_summary(),
                "converged": self.converged,
                "revocation_digest": digest,
            }
            return 200, resp, {"sealed": True, "converged": self.converged, "revocation_digest": digest}

        return 404, {"error": "unknown_endpoint", "method": method, "path": path}, {"error": "unknown_endpoint"}


def build_http_handler(engine: QuotaConvergenceEngine):
    class LeaseRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _reply(self, code: int, payload: dict[str, Any]) -> None:
            encoded = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            if self.path.split("?", 1)[0] == "/health":
                self._reply(200, {"status": "ok", "plan_id": SERVICE_PLAN_ID})
                return
            code, payload = engine.process_request("GET", self.path, {})
            self._reply(code, payload)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}
            code, payload = engine.process_request("POST", self.path, body)
            self._reply(code, payload)

    return LeaseRequestHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Vault PKI Lease Quota Convergence Service (WAL NDJSON)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9013)
    parser.add_argument("--wal", type=Path, default=Path("/var/lib/lease_loop/lease_wal.ndjson"))
    parser.add_argument("--gate-state", type=Path, default=Path("/var/lib/lease_loop/gate_state.json"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = parser.parse_args()

    engine = QuotaConvergenceEngine(args.wal, args.gate_state, args.log_dir)
    server = ThreadingHTTPServer((args.host, args.port), build_http_handler(engine))
    server.serve_forever()


if __name__ == "__main__":
    main()
