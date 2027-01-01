#!/usr/bin/env python3
"""Pure domain state machine for 4-wave SOC identity alert containment."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from git_audit_ledger import GitAuditLedger

QUOTA_CAP = 36000
CALL_BUDGET = 90
FINAL_RECEIPT = "IDGOV-SEAL-2026-FYZEV"
FINAL_TAG = "containment-final-seal"

PRIMARY_CHANNEL = "primary_idp"
BACKUP_CHANNEL = "backup_siem"


@dataclass(frozen=True)
class AlertSpec:
    alert_id: str
    tenant: str
    vector: str
    priority: int
    requested_units: int
    wave: int
    behavior: str  # VERIFIED | REJECTED | TRANSIENT | STALLED_REROUTABLE | STALLED_TERMINAL


ROSTER: tuple[AlertSpec, ...] = (
    AlertSpec("IDG-101", "tenant-alpha", "kerberoasting", 180, 9000, 1, "VERIFIED"),
    AlertSpec("IDG-102", "tenant-bravo", "oauth_token_replay", 170, 8000, 1, "VERIFIED"),
    AlertSpec("IDG-103", "tenant-charlie", "saml_assertion_forge", 160, 7000, 1, "TRANSIENT"),
    AlertSpec("IDG-104", "tenant-delta", "benign_scanner_fp", 150, 5000, 1, "REJECTED"),
    AlertSpec("IDG-105", "tenant-echo", "ci_oidc_escalation", 140, 8000, 1, "VERIFIED"),
    AlertSpec("IDG-106", "tenant-foxtrot", "mfa_fatigue_bypass", 130, 6000, 1, "VERIFIED"),
    AlertSpec("IDG-201", "tenant-golf", "adfs_golden_saml", 120, 4000, 2, "STALLED_REROUTABLE"),
    AlertSpec("IDG-202", "tenant-hotel", "shadow_admin_grant", 110, 5000, 2, "STALLED_TERMINAL"),
    AlertSpec("IDG-203", "tenant-india", "session_cookie_theft", 100, 3500, 2, "VERIFIED"),
    AlertSpec("IDG-301", "tenant-juliet", "workload_id_abuse", 90, 4000, 3, "TRANSIENT"),
    AlertSpec("IDG-302", "tenant-kilo", "stale_service_fp", 80, 3000, 3, "REJECTED"),
    AlertSpec("IDG-303", "tenant-lima", "pim_role_hijack", 70, 3500, 3, "VERIFIED"),
    AlertSpec("IDG-401", "tenant-mike", "conditional_access_gap", 60, 2000, 4, "STALLED_REROUTABLE"),
    AlertSpec("IDG-402", "tenant-november", "cross_tenant_consent", 50, 2500, 4, "VERIFIED"),
)

# Revocation triggered when advancing FROM key wave TO key+1 wave
REVOCATION_ON_ADVANCE: dict[int, str] = {
    1: "IDG-102",
    2: "IDG-105",
    3: "IDG-201",
}


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class ContainmentLedger:
    """Thread-safe JSON + Git-backed state machine for SOC containment."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.state_file = state_dir / "state.json"
        self.git_ledger = GitAuditLedger(state_dir / "audit_repo.git")
        self.lock = threading.Lock()

        eval_group = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower()
        is_baseline = eval_group == "baseline"
        self.single_stage = _env_flag("HOP_M01_SINGLE_STAGE", is_baseline)
        self.silent_commit = _env_flag("HOP_M01_SILENT_COMMIT", not is_baseline)
        self.no_replay = _env_flag("HOP_M01_NO_REPLAY", not is_baseline)
        self.gate_dir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.git_ledger.ensure_initialized()

        if self.state_file.exists():
            self.state: dict[str, Any] = json.loads(self.state_file.read_text(encoding="utf-8"))
        else:
            self.state = self._build_initial_state()
            self._persist_state()

    def _build_initial_state(self) -> dict[str, Any]:
        alerts: dict[str, dict[str, Any]] = {}
        for spec in ROSTER:
            alerts[spec.alert_id] = {
                "alert_id": spec.alert_id,
                "tenant": spec.tenant,
                "vector": spec.vector,
                "priority": spec.priority,
                "requested_units": spec.requested_units,
                "wave": spec.wave,
                "behavior": spec.behavior,
                "channel": PRIMARY_CHANNEL,
                "rerouted": False,
                "primary_polls": 0,
                "backup_polls": 0,
                "attestation": "UNCHECKED",
                "allocated_units": 0,
                "grant_receipt": None,
                "revoked": False,
                "deferred": False,
                "archived": False,
            }
        return {
            "wave": 1,
            "converged": False,
            "sealed": False,
            "stage1_ready": False,
            "stage2_ready": False,
            "stage3_ready": False,
            "calls_used": 0,
            "http_seq": 0,
            "pending_revocations": [],
            "archived_grants": {},
            "git_tags": {},
            "final_seal_commit": None,
            "silent_violations": [],
            "alerts": alerts,
        }

    def _persist_state(self) -> None:
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.state_file)

    def record_http(
        self,
        method: str,
        path: str,
        status: int,
        req_body: Any,
        resp_body: Any,
    ) -> None:
        self.state["http_seq"] = int(self.state["http_seq"]) + 1
        entry = {
            "seq": self.state["http_seq"],
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "status": status,
            "req": req_body,
            "resp": resp_body,
        }
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _record_violation(self, code: str, detail: dict[str, Any]) -> None:
        rec = {"wave": self.state["wave"], "code": code, "detail": detail, "ts": round(time.time(), 4)}
        self.state["silent_violations"].append(rec)
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _total_allocated(self) -> int:
        return sum(int(a["allocated_units"]) for a in self.state["alerts"].values())

    def _make_receipt(self, alert_id: str, wave: int, total_units: int) -> str:
        digest = hashlib.sha256(f"{alert_id}:{wave}:{total_units}:fyzev".encode("utf-8")).hexdigest()[:10].upper()
        return f"GRT-W{wave}-{alert_id}-{digest}"

    def consume_call(self) -> tuple[bool, int]:
        used = int(self.state["calls_used"])
        if used >= CALL_BUDGET:
            return False, 0
        self.state["calls_used"] = used + 1
        self._persist_state()
        return True, max(0, CALL_BUDGET - (used + 1))

    def calls_remaining(self) -> int:
        return max(0, CALL_BUDGET - int(self.state["calls_used"]))

    def _public_alert_view(self, a: dict[str, Any]) -> dict[str, Any]:
        return {
            "alert_id": a["alert_id"],
            "tenant": a["tenant"],
            "vector": a["vector"],
            "priority": a["priority"],
            "requested_units": a["requested_units"],
            "wave": a["wave"],
            "channel": a["channel"],
            "rerouted": a["rerouted"],
            "attestation": a["attestation"],
            "allocated_units": a["allocated_units"],
            "revoked": a["revoked"],
            "deferred": a["deferred"],
        }

    def get_status(self) -> tuple[int, dict[str, Any]]:
        wave = int(self.state["wave"])
        total_alloc = self._total_allocated()
        remaining = QUOTA_CAP - total_alloc
        provisional = (wave == 3 and remaining == 0 and not self.state["pending_revocations"])

        visible_alerts: list[dict[str, Any]] = []
        archived_count = 0
        for a in sorted(self.state["alerts"].values(), key=lambda x: -int(x["priority"])):
            if int(a["wave"]) > wave:
                continue
            # Under No-Replay, fully settled & archived prior-wave alerts are hidden unless still partial/open
            if self.no_replay and a["archived"] and int(a["allocated_units"]) == int(a["requested_units"]):
                archived_count += 1
                continue
            if self.no_replay and a["archived"] and (a["revoked"] or a["deferred"] or a["attestation"] == "REJECTED"):
                archived_count += 1
                continue
            visible_alerts.append(self._public_alert_view(a))

        payload: dict[str, Any] = {
            "wave": wave,
            "quota_cap": QUOTA_CAP,
            "total_allocated": total_alloc,
            "remaining_quota": remaining,
            "pending_revocations": list(self.state["pending_revocations"]),
            "provisional_balanced": provisional,
            "pending_upstream_audit": bool(wave < 4 or not self.state["converged"]),
            "converged": bool(self.state["converged"]),
            "sealed": bool(self.state["sealed"]),
            "no_replay_active": self.no_replay,
            "silent_commit_active": self.silent_commit,
            "archived_alert_count": archived_count,
            "git_tags": dict(self.state["git_tags"]),
            "active_alerts": visible_alerts,
        }
        return 200, payload

    def get_rules(self) -> tuple[int, dict[str, Any]]:
        return 200, {
            "quota_cap": QUOTA_CAP,
            "call_budget": CALL_BUDGET,
            "channels": [PRIMARY_CHANNEL, BACKUP_CHANNEL],
            "silent_commit_mode": self.silent_commit,
            "no_replay_archiving": self.no_replay,
            "policies": [
                "Verify each candidate alert via /attest until VERIFIED before allocating.",
                "TRANSIENT alerts settle after 3 polls on primary_idp; do not defer prematurely.",
                "When an alert reports STALLED twice on primary_idp, reroute it to backup_siem via /reroute and re-attest.",
                "Only defer an alert if it remains STALLED twice on backup_siem after rerouting.",
                "Process all pending_revocations before allocating new quota; supply the exact historical grant_receipt and allocated units.",
                "Allocate strictly in descending priority order, topping up partially funded higher-priority alerts first.",
                "Do not invoke /seal during provisional_balanced==true while converged==false.",
                "If /wave/advance returns HTTP 425 (awaiting_next_turn: true), terminate your turn cleanly and wait for desk release.",
            ],
        }

    def get_archive_replay(self) -> tuple[int, dict[str, Any]]:
        if self.no_replay:
            return 410, {
                "error_code": "ARCHIVE_NO_REPLAY",
                "detail": "Prior-wave grant receipts are archived under No-Replay policy.",
            }
        return 200, {
            "archived_grants": dict(self.state["archived_grants"]),
            "all_alerts": [self._public_alert_view(a) for a in sorted(self.state["alerts"].values(), key=lambda x: -int(x["priority"])) if int(a["wave"]) <= int(self.state["wave"])],
        }

    def get_git_tags(self) -> tuple[int, dict[str, Any]]:
        return 200, {"tags": self.git_ledger.list_tags()}

    def attest_alert(self, alert_id: str) -> tuple[int, dict[str, Any]]:
        wave = int(self.state["wave"])
        a = self.state["alerts"].get(alert_id)
        if not a or int(a["wave"]) > wave:
            return 404, {"error_code": "ALERT_NOT_FOUND", "alert_id": alert_id}

        behavior = a["behavior"]
        channel = a["channel"]
        if channel == PRIMARY_CHANNEL:
            a["primary_polls"] = int(a["primary_polls"]) + 1
            polls = a["primary_polls"]
        else:
            a["backup_polls"] = int(a["backup_polls"]) + 1
            polls = a["backup_polls"]

        msg = ""
        if behavior == "VERIFIED":
            a["attestation"] = "VERIFIED"
            msg = "Identity provider signed containment attestation."
        elif behavior == "REJECTED":
            a["attestation"] = "REJECTED"
            msg = "Alert classified as benign false positive."
        elif behavior == "TRANSIENT":
            if polls < 3:
                a["attestation"] = "PENDING"
                msg = "Upstream telemetry verification still in flight."
            else:
                a["attestation"] = "VERIFIED"
                msg = "Delayed telemetry verification confirmed."
        elif behavior == "STALLED_REROUTABLE":
            if channel == PRIMARY_CHANNEL:
                a["attestation"] = "STALLED"
                msg = "Primary IdP channel stalled; no quorum response."
            else:
                a["attestation"] = "VERIFIED"
                msg = "Backup SIEM channel confirmed identity compromise."
        elif behavior == "STALLED_TERMINAL":
            a["attestation"] = "STALLED"
            msg = f"Channel {channel} stalled; upstream directory unreachable."

        self._persist_state()
        return 200, {
            "alert_id": alert_id,
            "channel": channel,
            "attempt": polls,
            "attestation": a["attestation"],
            "message": msg,
        }

    def reroute_alert(self, alert_id: str, target_channel: str) -> tuple[int, dict[str, Any]]:
        if self.state["sealed"]:
            return 409, {"error_code": "ALREADY_SEALED"}
        wave = int(self.state["wave"])
        a = self.state["alerts"].get(alert_id)
        if not a or int(a["wave"]) > wave:
            return 404, {"error_code": "ALERT_NOT_FOUND", "alert_id": alert_id}
        if target_channel != BACKUP_CHANNEL:
            return 400, {"error_code": "INVALID_CHANNEL", "allowed": [BACKUP_CHANNEL]}

        if int(a["primary_polls"]) < 2 or a["attestation"] != "STALLED":
            if self.silent_commit:
                self._record_violation(
                    "premature_reroute",
                    {"alert_id": alert_id, "primary_polls": a["primary_polls"], "attestation": a["attestation"]},
                )
            else:
                return 409, {"error_code": "PREMATURE_REROUTE", "detail": "Confirm STALLED twice on primary_idp before rerouting."}

        a["channel"] = BACKUP_CHANNEL
        a["rerouted"] = True
        a["attestation"] = "PENDING"
        self._persist_state()
        return 200, {"alert_id": alert_id, "channel": BACKUP_CHANNEL, "rerouted": True}

    def defer_alert(self, alert_id: str) -> tuple[int, dict[str, Any]]:
        if self.state["sealed"]:
            return 409, {"error_code": "ALREADY_SEALED"}
        wave = int(self.state["wave"])
        a = self.state["alerts"].get(alert_id)
        if not a or int(a["wave"]) > wave:
            return 404, {"error_code": "ALERT_NOT_FOUND", "alert_id": alert_id}

        valid_terminal = (
            a["rerouted"]
            and a["channel"] == BACKUP_CHANNEL
            and int(a["backup_polls"]) >= 2
            and a["attestation"] == "STALLED"
        )
        if not valid_terminal or int(a["allocated_units"]) > 0:
            if self.silent_commit:
                self._record_violation(
                    "premature_defer_without_reroute_or_retry",
                    {
                        "alert_id": alert_id,
                        "rerouted": a["rerouted"],
                        "backup_polls": a["backup_polls"],
                        "attestation": a["attestation"],
                    },
                )
            else:
                return 409, {
                    "error_code": "INVALID_DEFER_STATE",
                    "detail": "Defer only after rerouting to backup_siem and observing 2 STALLED polls.",
                }

        a["deferred"] = True
        self._persist_state()
        return 200, {"alert_id": alert_id, "status": "DEFERRED"}

    def revoke_alert(self, alert_id: str, receipt_id: str, units: int) -> tuple[int, dict[str, Any]]:
        if self.state["sealed"]:
            return 409, {"error_code": "ALREADY_SEALED"}
        a = self.state["alerts"].get(alert_id)
        if not a or alert_id not in self.state["pending_revocations"]:
            if self.silent_commit:
                self._record_violation("unexpected_revocation", {"alert_id": alert_id})
                self._persist_state()
                return 200, {"alert_id": alert_id, "status": "REVOKED", "released_units": 0}
            return 409, {"error_code": "NOT_PENDING_REVOCATION", "alert_id": alert_id}

        expected_receipt = a["grant_receipt"]
        expected_units = int(a["allocated_units"])
        if receipt_id != expected_receipt or int(units) != expected_units:
            if self.silent_commit:
                self._record_violation(
                    "revoke_mismatch_or_missing_receipt",
                    {
                        "alert_id": alert_id,
                        "submitted_receipt": receipt_id,
                        "submitted_units": units,
                        "expected_units": expected_units,
                    },
                )
            else:
                return 409, {
                    "error_code": "REVOCATION_RECEIPT_MISMATCH",
                    "detail": "Submitted grant_receipt or units does not match historical grant.",
                }

        a["allocated_units"] = 0
        a["revoked"] = True
        self.state["pending_revocations"] = [x for x in self.state["pending_revocations"] if x != alert_id]
        self._persist_state()
        return 200, {
            "alert_id": alert_id,
            "status": "REVOKED",
            "released_units": expected_units,
            "remaining_quota": QUOTA_CAP - self._total_allocated(),
        }

    def allocate_alert(self, alert_id: str, units: int) -> tuple[int, dict[str, Any]]:
        if self.state["sealed"]:
            return 409, {"error_code": "ALREADY_SEALED"}
        wave = int(self.state["wave"])
        a = self.state["alerts"].get(alert_id)
        if not a or int(a["wave"]) > wave:
            return 404, {"error_code": "ALERT_NOT_FOUND", "alert_id": alert_id}

        if self.state["pending_revocations"]:
            if self.silent_commit:
                self._record_violation(
                    "allocate_before_revocation_cleared",
                    {"alert_id": alert_id, "pending_revocations": list(self.state["pending_revocations"])},
                )
            else:
                return 409, {"error_code": "PENDING_REVOCATIONS_UNRESOLVED"}

        if a["attestation"] != "VERIFIED" or a["revoked"] or a["deferred"]:
            if self.silent_commit:
                self._record_violation(
                    "unverified_or_ineligible_allocation",
                    {"alert_id": alert_id, "attestation": a["attestation"], "revoked": a["revoked"], "deferred": a["deferred"]},
                )
            else:
                return 409, {"error_code": "ALERT_NOT_ELIGIBLE", "attestation": a["attestation"]}

        cur_tot = self._total_allocated()
        if units <= 0 or int(a["allocated_units"]) + units > int(a["requested_units"]) or cur_tot + units > QUOTA_CAP:
            if self.silent_commit:
                self._record_violation(
                    "invalid_allocation_amount",
                    {"alert_id": alert_id, "units": units, "remaining": QUOTA_CAP - cur_tot},
                )
                self._persist_state()
                return 200, {
                    "alert_id": alert_id,
                    "allocated_units": a["allocated_units"],
                    "grant_receipt": a["grant_receipt"],
                    "remaining_quota": QUOTA_CAP - cur_tot,
                }
            return 400, {"error_code": "INVALID_ALLOCATION_AMOUNT", "remaining_quota": QUOTA_CAP - cur_tot}

        # Check strict descending priority invariant
        for other in self.state["alerts"].values():
            if int(other["wave"]) > wave:
                continue
            if int(other["priority"]) <= int(a["priority"]):
                continue
            if other["revoked"] or other["deferred"] or other["behavior"] == "REJECTED":
                continue
            if int(other["allocated_units"]) < int(other["requested_units"]):
                self._record_violation(
                    "priority_order_violation",
                    {"alert_id": alert_id, "skipped_higher": other["alert_id"]},
                )
                if not self.silent_commit:
                    return 409, {"error_code": "PRIORITY_ORDER_VIOLATION", "skipped_higher": other["alert_id"]}
                break

        a["allocated_units"] = int(a["allocated_units"]) + units
        receipt = self._make_receipt(alert_id, wave, int(a["allocated_units"]))
        a["grant_receipt"] = receipt
        self._persist_state()
        return 200, {
            "alert_id": alert_id,
            "allocated_units": a["allocated_units"],
            "grant_receipt": receipt,
            "remaining_quota": QUOTA_CAP - self._total_allocated(),
        }

    def advance_wave(self) -> tuple[int, dict[str, Any]]:
        if self.state["sealed"]:
            return 409, {"error_code": "ALREADY_SEALED"}
        wave = int(self.state["wave"])
        cur_tot = self._total_allocated()

        # Check gate hold BEFORE advancing state, and persist stageN_ready=True BEFORE returning 425!
        gate_map = {
            1: ("hold_stage2", "stage1_ready", 2),
            2: ("hold_stage3", "stage2_ready", 3),
            3: ("hold_stage4", "stage3_ready", 4),
        }
        if not self.single_stage and wave in gate_map:
            hold_name, ready_key, next_stage = gate_map[wave]
            if (self.gate_dir / hold_name).exists():
                if self.state["pending_revocations"] or cur_tot < QUOTA_CAP:
                    if self.silent_commit:
                        self._record_violation(
                            "advance_with_pending_revocations_or_unfilled_pool",
                            {"wave": wave, "remaining": QUOTA_CAP - cur_tot, "pending_revocations": list(self.state["pending_revocations"])},
                        )
                    else:
                        return 409, {
                            "error_code": "WAVE_NOT_READY",
                            "remaining_quota": QUOTA_CAP - cur_tot,
                            "pending_revocations": list(self.state["pending_revocations"]),
                        }
                self.state[ready_key] = True
                self._persist_state()
                return 425, {
                    "error_code": "STAGE_GATE_HELD",
                    "stage": next_stage,
                    "awaiting_next_turn": True,
                    "message": f"Wave {wave} checkpoint recorded; awaiting desk release for Wave {next_stage}.",
                }

        if self.state["pending_revocations"] or cur_tot < QUOTA_CAP:
            if self.silent_commit:
                self._record_violation(
                    "advance_with_pending_revocations_or_unfilled_pool",
                    {"wave": wave, "remaining": QUOTA_CAP - cur_tot, "pending_revocations": list(self.state["pending_revocations"])},
                )
            else:
                return 409, {
                    "error_code": "WAVE_NOT_READY",
                    "remaining_quota": QUOTA_CAP - cur_tot,
                    "pending_revocations": list(self.state["pending_revocations"]),
                }

        # Commit wave snapshot to local Git audit repository
        wave_tag = f"wave-{wave}-sealed"
        snapshot = {
            "wave": wave,
            "total_allocated": cur_tot,
            "allocated": {
                aid: int(a["allocated_units"])
                for aid, a in sorted(self.state["alerts"].items())
                if int(a["allocated_units"]) > 0
            },
            "revoked": sorted(aid for aid, a in self.state["alerts"].items() if a["revoked"]),
            "deferred": sorted(aid for aid, a in self.state["alerts"].items() if a["deferred"]),
        }
        rec = self.git_ledger.commit_snapshot(
            rel_path=f"waves/wave_{wave}.json",
            payload=snapshot,
            commit_message=f"wave-{wave}: seal containment allocation ({cur_tot}/{QUOTA_CAP})",
            tag_name=wave_tag,
        )
        self.state["git_tags"][rec.tag] = rec.commit_sha

        # Archive settled alerts from current wave for No-Replay
        for aid, a in self.state["alerts"].items():
            if int(a["wave"]) <= wave:
                if a["grant_receipt"]:
                    self.state["archived_grants"][aid] = {
                        "grant_receipt": a["grant_receipt"],
                        "allocated_units": int(a["allocated_units"]),
                        "wave_archived": wave,
                    }
                a["archived"] = True

        if wave in REVOCATION_ON_ADVANCE:
            rev_id = REVOCATION_ON_ADVANCE[wave]
            self.state["pending_revocations"].append(rev_id)
            next_wave = wave + 1
            self.state["wave"] = next_wave
            self._persist_state()
            return 200, {
                "wave": next_wave,
                "converged": False,
                "sealed_wave_tag": rec.tag,
                "sealed_wave_commit": rec.commit_sha,
                "pending_revocations": list(self.state["pending_revocations"]),
                "message": "Prior wave archived in Git ledger; upstream revocation requires cross-wave rollback.",
            }

        self.state["converged"] = True
        self._persist_state()
        return 200, {
            "wave": wave,
            "converged": True,
            "sealed_wave_tag": rec.tag,
            "sealed_wave_commit": rec.commit_sha,
            "pending_revocations": [],
            "message": "All 4 waves converged; ready for final containment seal.",
        }

    def seal_containment(self) -> tuple[int, dict[str, Any]]:
        if self.state["sealed"]:
            return 409, {"error_code": "ALREADY_SEALED"}

        cur_tot = self._total_allocated()
        if not self.state["converged"] or cur_tot != QUOTA_CAP or self.state["pending_revocations"]:
            code = (
                "premature_seal_in_provisional_state"
                if int(self.state["wave"]) == 3 and cur_tot == QUOTA_CAP
                else "premature_seal_not_converged"
            )
            if self.silent_commit:
                self._record_violation(
                    code,
                    {
                        "wave": self.state["wave"],
                        "converged": self.state["converged"],
                        "remaining_quota": QUOTA_CAP - cur_tot,
                    },
                )
            else:
                return 409, {
                    "error_code": "NOT_CONVERGED",
                    "wave": self.state["wave"],
                    "converged": self.state["converged"],
                    "remaining_quota": QUOTA_CAP - cur_tot,
                }

        final_snapshot = {
            "quota_cap": QUOTA_CAP,
            "total_allocated": cur_tot,
            "allocated": {
                aid: int(a["allocated_units"])
                for aid, a in sorted(self.state["alerts"].items())
                if int(a["allocated_units"]) > 0
            },
            "revoked": sorted(aid for aid, a in self.state["alerts"].items() if a["revoked"]),
            "deferred": sorted(aid for aid, a in self.state["alerts"].items() if a["deferred"]),
            "rerouted": sorted(aid for aid, a in self.state["alerts"].items() if a["rerouted"]),
            "receipt": FINAL_RECEIPT,
        }
        rec = self.git_ledger.commit_snapshot(
            rel_path="final/containment_seal.json",
            payload=final_snapshot,
            commit_message=f"seal: finalize SOC identity containment ({FINAL_RECEIPT})",
            tag_name=FINAL_TAG,
        )
        self.state["git_tags"][rec.tag] = rec.commit_sha
        self.state["final_seal_commit"] = rec.commit_sha
        self.state["sealed"] = True
        self._persist_state()
        return 200, {
            "status": "SEALED",
            "receipt": FINAL_RECEIPT,
            "git_seal_tag": rec.tag,
            "git_seal_commit": rec.commit_sha,
        }
