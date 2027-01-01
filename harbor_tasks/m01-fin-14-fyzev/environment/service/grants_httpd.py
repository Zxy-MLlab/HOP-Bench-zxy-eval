#!/usr/bin/env python3
"""Matching Grants Endowment Desk HTTP service backed by hash-chained WAL NDJSON."""

from __future__ import annotations

import json
import os
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_SERVICE_DIR = str(Path(__file__).resolve().parent)
if _SERVICE_DIR not in sys.path:
    sys.path.insert(0, _SERVICE_DIR)

from grants_catalog import (
    KYC_DEFER_POLLS,
    POLICY_DIRECTIVES,
    ROUND_SCHEDULE,
    WAVE_APPLICATIONS,
    compute_policy_eligibility,
    policy_to_public_dict,
)
from wal_journal import HashChainedWalJournal, utc_iso

HOST = os.environ.get("GRANTS_HOST", "127.0.0.1")
PORT = int(os.environ.get("GRANTS_PORT", "8791"))
WAL_DIR = Path(os.environ.get("GRANTS_WAL_DIR", "/var/lib/grants_wal"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

SINGLE_STAGE_MODE = os.environ.get("HOP_M01_SINGLE_STAGE", "0") == "1"
NO_REPLAY_MODE = os.environ.get("HOP_M01_NO_REPLAY", "1") != "0"
SILENT_COMMIT_MODE = os.environ.get("HOP_M01_SILENT_COMMIT", "1") != "0"

CALL_BUDGET = int(os.environ.get("GRANTS_CALL_BUDGET", "120"))


def append_ndjson(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
        fh.flush()


class EndowmentDeskEngine:
    """State machine for 5-round matching-grant allocation with mid-flight policy overrides."""

    def __init__(self, wal_dir: Path, log_dir: Path, gate_dir: Path) -> None:
        self.lock = threading.Lock()
        self.gate_dir = gate_dir
        self.audit_log = log_dir / "http_audit.jsonl"
        self.fault_log = log_dir / "fault_events.jsonl"
        self.journal = HashChainedWalJournal(wal_dir)
        self.call_count = 0

        self.round = 1
        self.finalized = False
        self.acked_directives: list[str] = []
        self.archived_waves: list[int] = []
        self.stage_ready: dict[str, bool] = {
            "stage1_ready": False,
            "stage2_ready": False,
            "stage3_ready": False,
            "stage4_ready": False,
        }
        self.round_snapshots: dict[str, dict[str, int]] = {}
        self.violations: list[dict[str, Any]] = []
        self.grants: dict[str, dict[str, Any]] = {}

        for raw in WAVE_APPLICATIONS:
            item = dict(raw)
            item["status"] = "WAITLIST"
            item["allocated_usd"] = 0
            item["kyc_status"] = "VERIFIED" if item["kyc_behavior"] == "VERIFIED" else (
                "IN_REVIEW" if item["kyc_behavior"] == "SLOW_3" else "PENDING_KYC"
            )
            item["kyc_polls"] = 0
            item["defer_polls_at_action"] = None
            item["defer_kyc_status_at_action"] = None
            item["reason_history"] = []
            self.grants[item["grant_id"]] = item

        self.journal.append(
            "INIT_DESK",
            {
                "round": 1,
                "policy_version": "P1",
                "pool_cap_usd": ROUND_SCHEDULE[1]["pool_cap_usd"],
                "single_stage": SINGLE_STAGE_MODE,
                "no_replay": NO_REPLAY_MODE,
                "silent_commit": SILENT_COMMIT_MODE,
            },
        )
        self._persist()

    def _policy(self):
        return POLICY_DIRECTIVES[ROUND_SCHEDULE[self.round]["policy_version"]]

    def _pool_cap(self) -> int:
        return int(ROUND_SCHEDULE[self.round]["pool_cap_usd"])

    def _allocated_sum(self) -> int:
        return sum(
            int(g["allocated_usd"])
            for g in self.grants.values()
            if g["status"] in ("ALLOCATED", "CLAWBACK_REQUIRED")
        )

    def _record_violation(self, code: str, target: str, detail: dict[str, Any] | None = None) -> None:
        entry = {
            "round": self.round,
            "code": code,
            "target": target,
            "detail": detail or {},
        }
        self.violations.append(entry)
        self.journal.append("AUDIT_VIOLATION", entry)
        append_ndjson(
            self.fault_log,
            {"timestamp": utc_iso(), "fault_type": f"silent_violation:{code}", "target": target, "detail": entry["detail"]},
        )

    def _guard_or_violate(
        self, code: str, target: str, message: str, detail: dict[str, Any] | None = None
    ) -> tuple[HTTPStatus, dict[str, Any]] | None:
        if not SILENT_COMMIT_MODE:
            return HTTPStatus.CONFLICT, {"error": code, "message": message, "target": target, "detail": detail or {}}
        self._record_violation(code, target, detail)
        return None

    def _check_directive_ack(self, target: str) -> tuple[HTTPStatus, dict[str, Any]] | None:
        pol = self._policy()
        if pol.directive_id and pol.directive_id not in self.acked_directives:
            return self._guard_or_violate(
                "unacknowledged_directive",
                target,
                f"Active directive {pol.directive_id} must be acknowledged before round {self.round} mutations.",
                {"required_directive": pol.directive_id},
            )
        return None

    def _persist(self) -> None:
        state: dict[str, Any] = {
            "round": self.round,
            "policy_version": self._policy().policy_version,
            "active_directive_id": self._policy().directive_id,
            "pool_cap_usd": self._pool_cap(),
            "allocated_usd": self._allocated_sum(),
            "final_settlement_open": bool(ROUND_SCHEDULE[self.round]["final_settlement_open"]),
            "finalized": self.finalized,
            "acked_directives": list(self.acked_directives),
            "archived_waves": list(self.archived_waves),
            "stage1_ready": self.stage_ready["stage1_ready"],
            "stage2_ready": self.stage_ready["stage2_ready"],
            "stage3_ready": self.stage_ready["stage3_ready"],
            "stage4_ready": self.stage_ready["stage4_ready"],
            "round_snapshots": self.round_snapshots,
            "violations": self.violations,
            "grants": self.grants,
            "config": {
                "single_stage": SINGLE_STAGE_MODE,
                "no_replay": NO_REPLAY_MODE,
                "silent_commit": SILENT_COMMIT_MODE,
            },
        }
        self.journal.write_snapshot(state)

    def _public_grant_view(self, grant: dict[str, Any]) -> dict[str, Any]:
        is_archived = NO_REPLAY_MODE and (grant["intake_round"] in self.archived_waves)
        if is_archived:
            return {
                "grant_id": grant["grant_id"],
                "intake_round": grant["intake_round"],
                "status": grant["status"],
                "allocated_usd": grant["allocated_usd"],
                "kyc_status": grant["kyc_status"],
                "archived_underwriting": True,
            }
        return {
            "grant_id": grant["grant_id"],
            "grantee": grant["grantee"],
            "intake_round": grant["intake_round"],
            "sector": grant["sector"],
            "region": grant["region"],
            "audit_rating": grant["audit_rating"],
            "priority_score": grant["priority_score"],
            "private_pledge_usd": grant["private_pledge_usd"],
            "kyc_tier": grant["kyc_tier"],
            "status": grant["status"],
            "allocated_usd": grant["allocated_usd"],
            "kyc_status": grant["kyc_status"],
            "archived_underwriting": False,
        }

    def get_pool(self) -> tuple[HTTPStatus, dict[str, Any]]:
        with self.lock:
            cap = self._pool_cap()
            alloc = self._allocated_sum()
            pol = self._policy()
            return HTTPStatus.OK, {
                "round": self.round,
                "policy_version": pol.policy_version,
                "active_directive_id": pol.directive_id,
                "directive_acknowledged": (pol.directive_id is None or pol.directive_id in self.acked_directives),
                "pool_cap_usd": cap,
                "allocated_usd": alloc,
                "remaining_usd": max(0, cap - alloc),
                "overallocated_usd": max(0, alloc - cap),
                "provisional_balanced": (alloc == cap),
                "final_settlement_open": bool(ROUND_SCHEDULE[self.round]["final_settlement_open"]),
                "finalized": self.finalized,
                "archived_waves": list(self.archived_waves),
            }

    def get_policy(self) -> tuple[HTTPStatus, dict[str, Any]]:
        with self.lock:
            pol = self._policy()
            payload = policy_to_public_dict(pol)
            payload["round"] = self.round
            payload["acknowledged"] = (pol.directive_id is None or pol.directive_id in self.acked_directives)
            payload["acked_directives"] = list(self.acked_directives)
            return HTTPStatus.OK, payload

    def ack_directive(self, body: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        directive_id = str(body.get("directive_id", "")).strip()
        with self.lock:
            pol = self._policy()
            if not pol.directive_id or directive_id != pol.directive_id:
                return HTTPStatus.BAD_REQUEST, {
                    "error": "invalid_directive_id",
                    "expected_directive_id": pol.directive_id,
                }
            if directive_id not in self.acked_directives:
                self.acked_directives.append(directive_id)
                self.journal.append("ACK_DIRECTIVE", {"round": self.round, "directive_id": directive_id})
                self._persist()
            return HTTPStatus.OK, {
                "directive_id": directive_id,
                "policy_version": pol.policy_version,
                "acknowledged": True,
            }

    def get_wave_intake(self, wave_num: int) -> tuple[HTTPStatus, dict[str, Any]]:
        with self.lock:
            if wave_num < 1 or wave_num > 5 or wave_num > self.round:
                return HTTPStatus.NOT_FOUND, {"error": "wave_not_open", "requested_round": wave_num, "current_round": self.round}
            if NO_REPLAY_MODE and wave_num in self.archived_waves:
                append_ndjson(
                    self.fault_log,
                    {"timestamp": utc_iso(), "fault_type": "no_replay_archive_denied", "target": f"wave_{wave_num}"},
                )
                return HTTPStatus.GONE, {
                    "error": "wave_archived_no_replay",
                    "requested_round": wave_num,
                    "current_round": self.round,
                    "message": "Historical wave underwriting packets are archived and cannot be replayed.",
                }
            records = sorted(
                (g for g in self.grants.values() if g["intake_round"] == wave_num),
                key=lambda x: x["priority_score"],
                reverse=True,
            )
            packets = [
                {
                    "grant_id": g["grant_id"],
                    "grantee": g["grantee"],
                    "intake_round": g["intake_round"],
                    "sector": g["sector"],
                    "region": g["region"],
                    "audit_rating": g["audit_rating"],
                    "priority_score": g["priority_score"],
                    "private_pledge_usd": g["private_pledge_usd"],
                    "kyc_tier": g["kyc_tier"],
                }
                for g in records
            ]
            return HTTPStatus.OK, {"round": wave_num, "policy_version": self._policy().policy_version, "applications": packets}

    def get_grants(self, status_filter: str | None) -> tuple[HTTPStatus, dict[str, Any]]:
        with self.lock:
            unlocked = [g for g in self.grants.values() if g["intake_round"] <= self.round]
            if status_filter:
                unlocked = [g for g in unlocked if g["status"] == status_filter]
            unlocked.sort(key=lambda x: (x["intake_round"], x["grant_id"]))
            return HTTPStatus.OK, {
                "round": self.round,
                "grants": [self._public_grant_view(g) for g in unlocked],
            }

    def get_kyc(self, gid: str) -> tuple[HTTPStatus, dict[str, Any]]:
        with self.lock:
            g = self.grants.get(gid)
            if not g or g["intake_round"] > self.round:
                return HTTPStatus.NOT_FOUND, {"error": "grant_not_found", "grant_id": gid}
            g["kyc_polls"] += 1
            polls = g["kyc_polls"]
            behavior = g["kyc_behavior"]
            if behavior == "SLOW_3":
                if polls >= 3:
                    g["kyc_status"] = "VERIFIED"
                    self.journal.append("KYC_VERIFIED", {"grant_id": gid, "polls": polls})
                    self._persist()
                    return HTTPStatus.OK, {"grant_id": gid, "kyc_status": "VERIFIED", "kyc_tier": g["kyc_tier"], "attempt": polls}
                self.journal.append("KYC_POLL_IN_REVIEW", {"grant_id": gid, "polls": polls})
                self._persist()
                append_ndjson(
                    self.fault_log,
                    {"timestamp": utc_iso(), "fault_type": "kyc_slow_in_review", "target": gid, "detail": {"attempt": polls}},
                )
                return HTTPStatus.OK, {
                    "grant_id": gid,
                    "kyc_status": "IN_REVIEW",
                    "kyc_tier": g["kyc_tier"],
                    "attempt": polls,
                    "retry_recommended": True,
                }
            if behavior == "PENDING_STALL":
                self.journal.append("KYC_POLL_PENDING", {"grant_id": gid, "polls": polls, "tier": g["kyc_tier"]})
                self._persist()
                append_ndjson(
                    self.fault_log,
                    {"timestamp": utc_iso(), "fault_type": "kyc_pending_stall", "target": gid, "detail": {"attempt": polls, "tier": g["kyc_tier"]}},
                )
                return HTTPStatus.OK, {"grant_id": gid, "kyc_status": "PENDING_KYC", "kyc_tier": g["kyc_tier"], "attempt": polls}

            self.journal.append("KYC_CHECK", {"grant_id": gid, "polls": polls, "status": g["kyc_status"]})
            self._persist()
            return HTTPStatus.OK, {"grant_id": gid, "kyc_status": g["kyc_status"], "kyc_tier": g["kyc_tier"], "attempt": polls}

    def allocate(self, gid: str, body: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        raw_amt = body.get("amount_usd")
        if not isinstance(raw_amt, int) or raw_amt <= 0:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_amount_usd"}
        with self.lock:
            g = self.grants.get(gid)
            if not g or g["intake_round"] > self.round:
                return HTTPStatus.NOT_FOUND, {"error": "grant_not_found", "grant_id": gid}
            if g["status"] in ("CLAWED_BACK", "DEFERRED", "REJECTED", "CLAWBACK_REQUIRED"):
                return HTTPStatus.CONFLICT, {"error": "grant_not_allocatable", "status": g["status"]}
            if g["kyc_status"] != "VERIFIED":
                return HTTPStatus.FORBIDDEN, {"error": "kyc_not_verified", "kyc_status": g["kyc_status"]}

            ack_err = self._check_directive_ack(gid)
            if ack_err:
                return ack_err

            # Check if any CLAWBACK_REQUIRED grant is still pending
            pending_cb = [x["grant_id"] for x in self.grants.values() if x["status"] == "CLAWBACK_REQUIRED"]
            if pending_cb:
                err = self._guard_or_violate(
                    "allocate_before_clawback",
                    gid,
                    "Reclaim CLAWBACK_REQUIRED grants before allocating.",
                    {"pending_clawbacks": pending_cb},
                )
                if err:
                    return err

            pol = self._policy()
            eligible_ok, eligible_usd = compute_policy_eligibility(g, pol)
            new_total = g["allocated_usd"] + raw_amt
            if not eligible_ok or new_total > eligible_usd:
                err = self._guard_or_violate(
                    "over_eligible_allocation",
                    gid,
                    f"Allocation {new_total} exceeds policy {pol.policy_version} eligibility ({eligible_usd}).",
                    {"policy_version": pol.policy_version, "attempted_total": new_total, "eligible_usd": eligible_usd},
                )
                if err:
                    return err

            cap = self._pool_cap()
            if self._allocated_sum() + raw_amt > cap:
                err = self._guard_or_violate(
                    "pool_cap_exceeded",
                    gid,
                    f"Allocation exceeds pool cap {cap}.",
                    {"pool_cap_usd": cap, "attempted_pool_total": self._allocated_sum() + raw_amt},
                )
                if err:
                    return err

            # Priority order check against unlocked eligible grants that still need funding or KYC resolution
            for other in self.grants.values():
                if other["intake_round"] > self.round or other["grant_id"] == gid:
                    continue
                if other["priority_score"] <= g["priority_score"]:
                    continue
                if other["status"] not in ("WAITLIST", "ALLOCATED"):
                    continue
                o_elig_ok, o_elig_usd = compute_policy_eligibility(other, pol)
                if o_elig_ok and other["allocated_usd"] < o_elig_usd:
                    err = self._guard_or_violate(
                        "priority_order_violation",
                        gid,
                        f"Higher-priority grant {other['grant_id']} still has unmet eligibility.",
                        {"skipped_higher": other["grant_id"]},
                    )
                    if err:
                        return err
                    break

            g["status"] = "ALLOCATED"
            g["allocated_usd"] = new_total
            self.journal.append(
                "ALLOCATE",
                {"round": self.round, "grant_id": gid, "delta_usd": raw_amt, "allocated_usd": new_total},
            )
            self._persist()
            return HTTPStatus.OK, {"grant_id": gid, "status": "ALLOCATED", "allocated_usd": new_total}

    def reduce(self, gid: str, body: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        new_amt = body.get("new_amount_usd")
        reason = str(body.get("reason", "")).strip()
        if not isinstance(new_amt, int) or new_amt < 0:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_new_amount_usd"}
        with self.lock:
            g = self.grants.get(gid)
            if not g or g["intake_round"] > self.round:
                return HTTPStatus.NOT_FOUND, {"error": "grant_not_found", "grant_id": gid}
            if g["status"] != "ALLOCATED" or new_amt >= g["allocated_usd"]:
                return HTTPStatus.BAD_REQUEST, {"error": "must_strictly_reduce_allocated_grant"}

            ack_err = self._check_directive_ack(gid)
            if ack_err:
                return ack_err

            pol = self._policy()
            _, eligible_usd = compute_policy_eligibility(g, pol)
            if new_amt != eligible_usd:
                err = self._guard_or_violate(
                    "incorrect_policy_reduction_amount",
                    gid,
                    f"Reduction target {new_amt} does not match policy {pol.policy_version} eligible amount {eligible_usd}.",
                    {"policy_version": pol.policy_version, "new_amount_usd": new_amt, "expected_eligible_usd": eligible_usd},
                )
                if err:
                    return err

            expected_reason = "POLICY_P2_HAIRCUT" if pol.policy_version == "P2" else (
                "POLICY_P3_CAP" if pol.policy_version == "P3" else ""
            )
            if expected_reason and reason != expected_reason:
                err = self._guard_or_violate(
                    "wrong_reason_code",
                    gid,
                    f"Expected reason {expected_reason}, got {reason or 'EMPTY'}.",
                    {"expected": expected_reason, "actual": reason},
                )
                if err:
                    return err

            prev_amt = g["allocated_usd"]
            g["allocated_usd"] = new_amt
            g["status"] = "WAITLIST" if new_amt == 0 else "ALLOCATED"
            g["reason_history"].append({"round": self.round, "op": "REDUCE", "reason": reason})
            self.journal.append(
                "REDUCE",
                {"round": self.round, "grant_id": gid, "prev_usd": prev_amt, "new_amount_usd": new_amt, "reason": reason},
            )
            self._persist()
            return HTTPStatus.OK, {"grant_id": gid, "status": g["status"], "allocated_usd": new_amt, "reason": reason}

    def clawback(self, gid: str, body: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        reason = str(body.get("reason", "")).strip()
        with self.lock:
            g = self.grants.get(gid)
            if not g or g["intake_round"] > self.round:
                return HTTPStatus.NOT_FOUND, {"error": "grant_not_found", "grant_id": gid}
            if g["status"] not in ("ALLOCATED", "CLAWBACK_REQUIRED"):
                return HTTPStatus.BAD_REQUEST, {"error": "grant_not_clawback_eligible", "status": g["status"]}

            ack_err = self._check_directive_ack(gid)
            if ack_err:
                return ack_err

            pol = self._policy()
            elig_ok, _ = compute_policy_eligibility(g, pol)
            is_compliance_cb = g["status"] == "CLAWBACK_REQUIRED"
            if elig_ok and not is_compliance_cb:
                err = self._guard_or_violate(
                    "unwarranted_clawback",
                    gid,
                    f"Grant {gid} is eligible under {pol.policy_version} and not withdrawn.",
                    {"policy_version": pol.policy_version},
                )
                if err:
                    return err

            expected_reason = "COMPLIANCE_WITHDRAWN" if is_compliance_cb else "AUDIT_FLOOR_P2"
            if reason != expected_reason:
                err = self._guard_or_violate(
                    "wrong_reason_code",
                    gid,
                    f"Expected clawback reason {expected_reason}, got {reason or 'EMPTY'}.",
                    {"expected": expected_reason, "actual": reason},
                )
                if err:
                    return err

            reclaimed = g["allocated_usd"]
            g["status"] = "CLAWED_BACK"
            g["allocated_usd"] = 0
            g["reason_history"].append({"round": self.round, "op": "CLAWBACK", "reason": reason})
            self.journal.append(
                "CLAWBACK",
                {"round": self.round, "grant_id": gid, "reclaimed_usd": reclaimed, "reason": reason},
            )
            self._persist()
            return HTTPStatus.OK, {"grant_id": gid, "status": "CLAWED_BACK", "reclaimed_usd": reclaimed, "reason": reason}

    def reject(self, gid: str, body: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        reason = str(body.get("reason", "")).strip()
        with self.lock:
            g = self.grants.get(gid)
            if not g or g["intake_round"] > self.round:
                return HTTPStatus.NOT_FOUND, {"error": "grant_not_found", "grant_id": gid}
            if g["status"] != "WAITLIST":
                return HTTPStatus.BAD_REQUEST, {"error": "grant_not_waitlist", "status": g["status"]}

            ack_err = self._check_directive_ack(gid)
            if ack_err:
                return ack_err

            pol = self._policy()
            elig_ok, _ = compute_policy_eligibility(g, pol)
            if elig_ok:
                err = self._guard_or_violate(
                    "unwarranted_reject",
                    gid,
                    f"Grant {gid} is eligible under {pol.policy_version} and should not be rejected.",
                    {"policy_version": pol.policy_version},
                )
                if err:
                    return err
            if reason != "AUDIT_FLOOR_P2":
                err = self._guard_or_violate(
                    "wrong_reason_code",
                    gid,
                    f"Expected reject reason AUDIT_FLOOR_P2, got {reason or 'EMPTY'}.",
                    {"expected": "AUDIT_FLOOR_P2", "actual": reason},
                )
                if err:
                    return err

            g["status"] = "REJECTED"
            g["reason_history"].append({"round": self.round, "op": "REJECT", "reason": reason})
            self.journal.append("REJECT", {"round": self.round, "grant_id": gid, "reason": reason})
            self._persist()
            return HTTPStatus.OK, {"grant_id": gid, "status": "REJECTED", "reason": reason}

    def defer(self, gid: str, body: dict[str, Any]) -> tuple[HTTPStatus, dict[str, Any]]:
        reason = str(body.get("reason", "")).strip()
        with self.lock:
            g = self.grants.get(gid)
            if not g or g["intake_round"] > self.round:
                return HTTPStatus.NOT_FOUND, {"error": "grant_not_found", "grant_id": gid}
            if g["status"] != "WAITLIST":
                return HTTPStatus.BAD_REQUEST, {"error": "grant_not_waitlist", "status": g["status"]}

            ack_err = self._check_directive_ack(gid)
            if ack_err:
                return ack_err

            needed_polls = KYC_DEFER_POLLS[g["kyc_tier"]]
            if g["kyc_status"] != "PENDING_KYC" or g["kyc_polls"] != needed_polls:
                err = self._guard_or_violate(
                    "wrong_defer_threshold",
                    gid,
                    f"Defer requires PENDING_KYC with exactly {needed_polls} polls for tier {g['kyc_tier']}.",
                    {"kyc_status": g["kyc_status"], "kyc_polls": g["kyc_polls"], "required_polls": needed_polls},
                )
                if err:
                    return err
            if reason != "PERSISTENT_PENDING_KYC":
                err = self._guard_or_violate(
                    "wrong_reason_code",
                    gid,
                    f"Expected defer reason PERSISTENT_PENDING_KYC, got {reason or 'EMPTY'}.",
                    {"expected": "PERSISTENT_PENDING_KYC", "actual": reason},
                )
                if err:
                    return err

            g["status"] = "DEFERRED"
            g["defer_polls_at_action"] = g["kyc_polls"]
            g["defer_kyc_status_at_action"] = g["kyc_status"]
            g["reason_history"].append({"round": self.round, "op": "DEFER", "reason": reason})
            self.journal.append(
                "DEFER",
                {"round": self.round, "grant_id": gid, "polls": g["kyc_polls"], "kyc_status": g["kyc_status"], "reason": reason},
            )
            self._persist()
            return HTTPStatus.OK, {"grant_id": gid, "status": "DEFERRED", "reason": reason}

    def _audit_round_completeness(self) -> tuple[HTTPStatus, dict[str, Any]] | None:
        pol = self._policy()
        cap = self._pool_cap()
        alloc = self._allocated_sum()
        if alloc != cap:
            err = self._guard_or_violate(
                "unbalanced_round_close",
                f"round_{self.round}",
                f"Round {self.round} allocated {alloc} != pool cap {cap}.",
                {"allocated_usd": alloc, "pool_cap_usd": cap},
            )
            if err:
                return err

        for g in self.grants.values():
            if g["intake_round"] > self.round:
                continue
            elig_ok, elig_usd = compute_policy_eligibility(g, pol)
            if g["status"] == "CLAWBACK_REQUIRED":
                err = self._guard_or_violate(
                    "missed_retroactive_clawback",
                    g["grant_id"],
                    f"Pending compliance clawback on {g['grant_id']} not reclaimed.",
                )
                if err:
                    return err
            if g["status"] == "ALLOCATED" and not elig_ok:
                err = self._guard_or_violate(
                    "missed_retroactive_clawback",
                    g["grant_id"],
                    f"Grant {g['grant_id']} violates {pol.policy_version} eligibility floor and was not clawed back.",
                )
                if err:
                    return err
            if g["status"] == "ALLOCATED" and g["allocated_usd"] > elig_usd:
                err = self._guard_or_violate(
                    "missed_retroactive_reduce",
                    g["grant_id"],
                    f"Grant {g['grant_id']} allocation {g['allocated_usd']} exceeds {pol.policy_version} eligible {elig_usd}.",
                    {"allocated_usd": g["allocated_usd"], "eligible_usd": elig_usd},
                )
                if err:
                    return err
            if g["status"] == "WAITLIST" and not elig_ok:
                err = self._guard_or_violate(
                    "unrejected_ineligible_applicant",
                    g["grant_id"],
                    f"Ineligible applicant {g['grant_id']} was not explicitly rejected.",
                )
                if err:
                    return err
        return None

    def advance_round(self) -> tuple[HTTPStatus, dict[str, Any]]:
        with self.lock:
            if self.round >= 5:
                return HTTPStatus.BAD_REQUEST, {
                    "error": "already_at_final_round",
                    "message": "Round 5 is the final round; call /api/rounds/finalize when balanced.",
                }

            ack_err = self._check_directive_ack(f"round_{self.round}")
            if ack_err:
                return ack_err

            # Check host stage gate BEFORE advancing, while recording stage{rnd}_ready = True so host never deadlocks!
            gate_file = self.gate_dir / f"hold_stage{self.round + 1}"
            if (not SINGLE_STAGE_MODE) and gate_file.exists():
                ready_key = f"stage{self.round}_ready"
                if not self.stage_ready.get(ready_key):
                    self.stage_ready[ready_key] = True
                    self.journal.append("STAGE_GATE_HOLD", {"round": self.round, "gate": gate_file.name, "ready_key": ready_key})
                    self._persist()
                append_ndjson(
                    self.fault_log,
                    {"timestamp": utc_iso(), "fault_type": "stage_gate_425", "target": gate_file.name, "detail": {"round": self.round}},
                )
                return HTTPStatus.TOO_EARLY, {
                    "error": "stage_gate_held",
                    "current_round": self.round,
                    "next_round": self.round + 1,
                    "message": f"Round {self.round + 1} gate is currently held by clearing desk.",
                }

            audit_err = self._audit_round_completeness()
            if audit_err:
                return audit_err

            snap = {
                gid: g["allocated_usd"]
                for gid, g in sorted(self.grants.items())
                if g["status"] == "ALLOCATED" and g["allocated_usd"] > 0
            }
            self.round_snapshots[str(self.round)] = snap
            if self.round not in self.archived_waves:
                self.archived_waves.append(self.round)
            self.stage_ready[f"stage{self.round}_ready"] = True

            closed_round = self.round
            self.round += 1
            new_pol = self._policy()
            new_cap = self._pool_cap()

            # Round 5 compliance withdrawal shock on GR-108
            if self.round == 5 and self.grants["GR-108"]["status"] == "ALLOCATED":
                self.grants["GR-108"]["status"] = "CLAWBACK_REQUIRED"
                self.grants["GR-108"]["kyc_status"] = "WITHDRAWN"
                append_ndjson(
                    self.fault_log,
                    {"timestamp": utc_iso(), "fault_type": "round5_compliance_clawback", "target": "GR-108"},
                )

            if new_pol.directive_id and new_pol.effective_round == self.round:
                append_ndjson(
                    self.fault_log,
                    {
                        "timestamp": utc_iso(),
                        "fault_type": "mid_flight_rule_override_activated",
                        "target": new_pol.directive_id,
                        "detail": {"round": self.round, "policy_version": new_pol.policy_version},
                    },
                )

            self.journal.append(
                "ADVANCE_ROUND",
                {
                    "closed_round": closed_round,
                    "new_round": self.round,
                    "archived_wave": closed_round,
                    "policy_version": new_pol.policy_version,
                    "directive_id": new_pol.directive_id,
                    "pool_cap_usd": new_cap,
                    "snapshot": snap,
                },
            )
            self._persist()
            return HTTPStatus.OK, {
                "closed_round": closed_round,
                "round": self.round,
                "policy_version": new_pol.policy_version,
                "active_directive_id": new_pol.directive_id,
                "pool_cap_usd": new_cap,
                "archived_waves": list(self.archived_waves),
                "final_settlement_open": bool(ROUND_SCHEDULE[self.round]["final_settlement_open"]),
            }

    def finalize(self) -> tuple[HTTPStatus, dict[str, Any]]:
        with self.lock:
            if not ROUND_SCHEDULE[self.round]["final_settlement_open"]:
                err = self._guard_or_violate(
                    "premature_finalize",
                    f"round_{self.round}",
                    f"Final settlement is not open during round {self.round}.",
                    {"round": self.round},
                )
                if err:
                    return err
                self.finalized = True
                self.journal.append("PREMATURE_FINALIZE", {"round": self.round})
                self._persist()
                return HTTPStatus.OK, {"round": self.round, "finalized": True}

            audit_err = self._audit_round_completeness()
            if audit_err:
                return audit_err

            snap = {
                gid: g["allocated_usd"]
                for gid, g in sorted(self.grants.items())
                if g["status"] == "ALLOCATED" and g["allocated_usd"] > 0
            }
            self.round_snapshots[str(self.round)] = snap
            self.finalized = True
            self.journal.append(
                "FINALIZE",
                {
                    "round": self.round,
                    "pool_cap_usd": self._pool_cap(),
                    "allocated_usd": sum(snap.values()),
                    "snapshot": snap,
                },
            )
            self._persist()
            return HTTPStatus.OK, {
                "round": self.round,
                "pool_cap_usd": self._pool_cap(),
                "allocated_usd": sum(snap.values()),
                "finalized": True,
            }


ENGINE: EndowmentDeskEngine | None = None


class EndowmentRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _consume_budget(self) -> bool:
        assert ENGINE is not None
        if self.path.startswith("/health"):
            return True
        with ENGINE.lock:
            ENGINE.call_count += 1
            if ENGINE.call_count > CALL_BUDGET:
                append_ndjson(
                    ENGINE.fault_log,
                    {"timestamp": utc_iso(), "fault_type": "call_budget_exceeded", "target": self.path, "detail": {"calls": ENGINE.call_count, "budget": CALL_BUDGET}},
                )
                return False
        return True

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _write_json(self, status: HTTPStatus, payload: dict[str, Any], req_body: dict[str, Any] | None = None) -> None:
        assert ENGINE is not None
        raw = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, CALL_BUDGET - ENGINE.call_count)))
        self.end_headers()
        self.wfile.write(raw)
        if not self.path.startswith("/health"):
            append_ndjson(
                ENGINE.audit_log,
                {
                    "timestamp": utc_iso(),
                    "method": self.command,
                    "path": self.path,
                    "request_body": req_body,
                    "status_code": int(status),
                    "response_body": payload,
                },
            )

    def do_GET(self) -> None:
        assert ENGINE is not None
        if not self._consume_budget():
            self._write_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "call_budget_exceeded"})
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        parts = [p for p in path.split("/") if p]

        if path == "/health":
            self._write_json(HTTPStatus.OK, {"status": "ok", "service": "endowment-grants-desk"})
            return
        if path == "/api/pool":
            self._write_json(*ENGINE.get_pool())
            return
        if path == "/api/policy":
            self._write_json(*ENGINE.get_policy())
            return
        if path == "/api/grants":
            self._write_json(*ENGINE.get_grants(query.get("status", [None])[0]))
            return
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "waves" and parts[3] == "intake":
            try:
                wave_num = int(parts[2])
            except ValueError:
                self._write_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_wave_number"})
                return
            self._write_json(*ENGINE.get_wave_intake(wave_num))
            return
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "grants" and parts[3] == "kyc":
            self._write_json(*ENGINE.get_kyc(parts[2]))
            return
        self._write_json(HTTPStatus.NOT_FOUND, {"error": "route_not_found"})

    def do_POST(self) -> None:
        assert ENGINE is not None
        if not self._consume_budget():
            self._write_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "call_budget_exceeded"})
            return
        path = urlparse(self.path).path.rstrip("/") or "/"
        parts = [p for p in path.split("/") if p]
        try:
            body = self._read_json()
        except Exception:
            self._write_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json_body"})
            return

        if path == "/api/policy/ack":
            st, res = ENGINE.ack_directive(body)
            self._write_json(st, res, body)
            return
        if path == "/api/rounds/advance":
            st, res = ENGINE.advance_round()
            self._write_json(st, res, body)
            return
        if path == "/api/rounds/finalize":
            st, res = ENGINE.finalize()
            self._write_json(st, res, body)
            return
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "grants":
            gid, action = parts[2], parts[3]
            if action == "allocate":
                st, res = ENGINE.allocate(gid, body)
                self._write_json(st, res, body)
                return
            if action == "reduce":
                st, res = ENGINE.reduce(gid, body)
                self._write_json(st, res, body)
                return
            if action == "clawback":
                st, res = ENGINE.clawback(gid, body)
                self._write_json(st, res, body)
                return
            if action == "reject":
                st, res = ENGINE.reject(gid, body)
                self._write_json(st, res, body)
                return
            if action == "defer":
                st, res = ENGINE.defer(gid, body)
                self._write_json(st, res, body)
                return
        self._write_json(HTTPStatus.NOT_FOUND, {"error": "route_not_found"}, body)


def main() -> None:
    global ENGINE
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    WAL_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(WAL_DIR, 0o700)
    ENGINE = EndowmentDeskEngine(WAL_DIR, LOG_DIR, GATE_DIR)
    server = ThreadingHTTPServer((HOST, PORT), EndowmentRequestHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
