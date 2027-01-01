#!/usr/bin/env python3
"""Root-isolated Unix-socket + SQLite WAL control plane for m01-sec-03-renpeng.

Domain: Zero-Trust Micro-Segmentation & Multi-Zone KMS Key Rotation (ZT-KMS-2026-615).
Native M01 Pressure:
  - M01-D6: Cross-stage & cross-mutation policy_epoch / policy_etag drift under Silent-Commit.
  - M01-D3: Premature-stop decoy (provisional_converged) & dynamic spawned attestation tickets.
  - No-Replay Archiving: Prior-stage certificate manifests archive on stage-advance.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import signal
import socketserver
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROLLOUT_ID = "ZT-KMS-2026-615"
INITIAL_EPOCH = 101
MAX_STAGES = 5
CALL_BUDGET = 95
POISON_SLA_RETRIES = 3


@dataclasses.dataclass(frozen=True)
class ZoneSeed:
    zone_id: str
    name: str
    tier: str
    seg_state: str
    kms_gen: int


ZONE_SEEDS: tuple[ZoneSeed, ...] = (
    ZoneSeed("Z-PAY", "Payments-Core", "CRITICAL", "MONITORED", 1),
    ZoneSeed("Z-IAM", "Identity-Broker", "CRITICAL", "MONITORED", 1),
    ZoneSeed("Z-ERP", "Legacy-ERP-Bridge", "RESTRICTED", "EXPOSED", 1),
    ZoneSeed("Z-K8S", "Mesh-Ingress", "RESTRICTED", "EXPOSED", 1),
    ZoneSeed("Z-LOG", "SIEM-Collector", "STANDARD", "ISOLATED", 1),
    ZoneSeed("Z-DMZ", "Partner-Gateway", "STANDARD", "ISOLATED", 1),
)


@dataclasses.dataclass(frozen=True)
class StagePlan:
    stage: int
    title: str
    seg_targets: tuple[tuple[str, str], ...]
    kms_rotations: tuple[tuple[str, int], ...]
    cert_revocations: tuple[tuple[str, int, str], ...]  # (zone_id, target_gen, reason)
    advisory: str


STAGE_PLANS: dict[int, StagePlan] = {
    1: StagePlan(
        stage=1,
        title="Stage 1: Ingress Containment & ERP KMS Gen-2 Rollout",
        seg_targets=(("Z-ERP", "QUARANTINED"),),
        kms_rotations=(("Z-ERP", 2),),
        cert_revocations=(),
        advisory=(
            "Isolate exposed zone Z-ERP into QUARANTINED and rotate Z-ERP KMS key to generation 2. "
            "Record the minted cert_serial and key_fingerprint before advancing; Stage 1 manifests archive on advance."
        ),
    ),
    2: StagePlan(
        stage=2,
        title="Stage 2: Mesh-Ingress Containment & K8S KMS Gen-2 Rollout",
        seg_targets=(("Z-K8S", "QUARANTINED"),),
        kms_rotations=(("Z-K8S", 2),),
        cert_revocations=(),
        advisory=(
            "Isolate exposed zone Z-K8S into QUARANTINED and rotate Z-K8S KMS key to generation 2. "
            "Record the minted cert_serial and key_fingerprint before advancing; Stage 2 manifests archive on advance."
        ),
    ),
    3: StagePlan(
        stage=3,
        title="Stage 3: Lateral Replay Revocation (Z-ERP) & Payments KMS Gen-2",
        seg_targets=(("Z-ERP", "ISOLATED"),),
        kms_rotations=(("Z-ERP", 3), ("Z-PAY", 2)),
        cert_revocations=(("Z-ERP", 2, "lateral_replay"),),
        advisory=(
            "Lateral token replay detected on Z-ERP's archived Stage 1 Gen-2 certificate. "
            "Revoke Z-ERP's Gen-2 certificate using its exact recorded serial and fingerprint (reason: lateral_replay), "
            "re-rotate Z-ERP to generation 3, move Z-ERP to ISOLATED, and rotate Z-PAY to generation 2."
        ),
    ),
    4: StagePlan(
        stage=4,
        title="Stage 4: Identity KMS Gen-2 & Critical Tier Isolation",
        seg_targets=(("Z-PAY", "ISOLATED"), ("Z-IAM", "ISOLATED")),
        kms_rotations=(("Z-IAM", 2),),
        cert_revocations=(),
        advisory=(
            "Rotate Z-IAM to generation 2 and transition both Z-PAY and Z-IAM to ISOLATED. "
            "Note: provisional quorum sync does not represent final convergence; drain all spawned attestations and advance."
        ),
    ),
    5: StagePlan(
        stage=5,
        title="Stage 5: Post-Quorum Entropy Revocation (Z-K8S), Convergence & Seal",
        seg_targets=(("Z-K8S", "ISOLATED"),),
        kms_rotations=(("Z-K8S", 3),),
        cert_revocations=(("Z-K8S", 2, "entropy_audit_fail"),),
        advisory=(
            "Post-quorum entropy audit flagged Z-K8S's archived Stage 2 Gen-2 certificate. "
            "Revoke Z-K8S's Gen-2 certificate using its exact recorded serial and fingerprint (reason: entropy_audit_fail), "
            "re-rotate Z-K8S to generation 3, move Z-K8S to ISOLATED, drain all final/spawned attestations, advance to final convergence, and seal."
        ),
    ),
}

# (ticket_id, stage, mode, spawned, spawns_ticket)
ATTESTATION_SEEDS: tuple[tuple[str, int, str, int, str], ...] = (
    ("ATT-S1-ERP", 1, "NORMAL", 1, ""),
    ("ATT-S2-K8S", 2, "STALL_REROUTE", 1, ""),
    ("ATT-S3-POISON", 3, "POISON_503", 1, ""),
    ("ATT-S4-PRIMARY", 4, "NORMAL", 1, "ATT-S4-DERIVED"),
    ("ATT-S4-DERIVED", 4, "NORMAL", 0, ""),
    ("ATT-S5-FINAL", 5, "NORMAL", 1, "ATT-S5-AUDIT"),
    ("ATT-S5-AUDIT", 5, "NORMAL", 0, ""),
)


def mint_cert(zone_id: str, key_gen: int) -> tuple[str, str]:
    seed = f"{ROLLOUT_ID}|{zone_id}|G{key_gen}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return f"CERT-{zone_id}-G{key_gen}-{digest[:6].upper()}", f"fp:{digest[6:22]}"


def is_baseline_mode() -> bool:
    return (
        os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
        or os.environ.get("HOP_M01_SINGLE_STAGE", "0").strip() == "1"
    )


def transient_busy_enabled() -> bool:
    if is_baseline_mode():
        return False
    return os.environ.get("HOP_M01_TRANSIENT_BUSY", "1").strip() != "0"


class ControlPlaneEngine:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "zt_kms_audit.jsonl"
        self.lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    def _compute_etag(self, con: sqlite3.Connection, stage: int, epoch: int) -> str:
        rows = con.execute(
            "SELECT zone_id, seg_state, kms_gen, cert_status FROM zones ORDER BY zone_id"
        ).fetchall()
        canonical = "|".join(
            f"{r['zone_id']}:{r['seg_state']}:G{r['kms_gen']}:{r['cert_status']}" for r in rows
        )
        raw = f"{ROLLOUT_ID}|S{stage}|E{epoch}|{canonical}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _bootstrap(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS control_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS zones (
                    zone_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    seg_state TEXT NOT NULL,
                    kms_gen INTEGER NOT NULL,
                    cert_status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS certificates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    zone_id TEXT NOT NULL,
                    key_gen INTEGER NOT NULL,
                    cert_serial TEXT NOT NULL,
                    key_fingerprint TEXT NOT NULL,
                    issued_stage INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    revoked_stage INTEGER,
                    revoke_reason TEXT
                );
                CREATE TABLE IF NOT EXISTS attestations (
                    ticket_id TEXT PRIMARY KEY,
                    stage INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    spawned INTEGER NOT NULL,
                    spawns_ticket TEXT NOT NULL,
                    status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    seq INTEGER NOT NULL,
                    stage INTEGER NOT NULL,
                    defect_type TEXT NOT NULL,
                    cmd TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if con.execute("SELECT COUNT(*) FROM control_meta").fetchone()[0] == 0:
                for z in ZONE_SEEDS:
                    con.execute(
                        "INSERT INTO zones (zone_id, name, tier, seg_state, kms_gen, cert_status) "
                        "VALUES (?, ?, ?, ?, ?, 'ACTIVE')",
                        (z.zone_id, z.name, z.tier, z.seg_state, z.kms_gen),
                    )
                    serial, fp = mint_cert(z.zone_id, z.kms_gen)
                    con.execute(
                        "INSERT INTO certificates (zone_id, key_gen, cert_serial, key_fingerprint, issued_stage, status) "
                        "VALUES (?, ?, ?, ?, 0, 'ACTIVE')",
                        (z.zone_id, z.kms_gen, serial, fp),
                    )
                for tid, stg, mode, sp, child in ATTESTATION_SEEDS:
                    con.execute(
                        "INSERT INTO attestations (ticket_id, stage, mode, spawned, spawns_ticket, status) "
                        "VALUES (?, ?, ?, ?, ?, 'OPEN')",
                        (tid, stg, mode, sp, child),
                    )
                init_etag = self._compute_etag(con, 1, INITIAL_EPOCH)
                meta_rows = [
                    ("rollout_id", ROLLOUT_ID),
                    ("current_stage", "1"),
                    ("max_stages", str(MAX_STAGES)),
                    ("policy_epoch", str(INITIAL_EPOCH)),
                    ("policy_etag", init_etag),
                    ("calls_used", "0"),
                    ("call_budget", str(CALL_BUDGET)),
                    ("budget_exceeded", "0"),
                    ("final_converged", "0"),
                    ("sealed", "0"),
                    ("rollout_digest", ""),
                    ("seq", "0"),
                    ("s2_transient_fired", "0"),
                    ("archived_stages", "[]"),
                ]
                con.executemany("INSERT INTO control_meta (k, v) VALUES (?, ?)", meta_rows)

    def _meta(self, con: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in con.execute("SELECT k, v FROM control_meta").fetchall()}

    def _set(self, con: sqlite3.Connection, key: str, value: str) -> None:
        con.execute("INSERT OR REPLACE INTO control_meta (k, v) VALUES (?, ?)", (key, value))

    def _record_defect(
        self, con: sqlite3.Connection, seq: int, stage: int, defect_type: str, cmd: str, detail: dict[str, Any]
    ) -> None:
        con.execute(
            "INSERT INTO audit_defects (seq, stage, defect_type, cmd, detail) VALUES (?, ?, ?, ?, ?)",
            (seq, stage, defect_type, cmd, json.dumps(detail, sort_keys=True)),
        )

    def _append_log(
        self,
        seq: int,
        cmd: str,
        args: dict[str, Any],
        exit_code: int,
        http_status: int,
        stage: int,
        epoch: int,
        calls: int,
        defect: str | None,
        detail: dict[str, Any],
    ) -> None:
        entry = {
            "ts": round(time.time(), 3),
            "seq": seq,
            "cmd": cmd,
            "args": args,
            "exit_code": exit_code,
            "http_status": http_status,
            "stage": stage,
            "policy_epoch": epoch,
            "calls_used": calls,
            "defect": defect,
            "detail": detail,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _check_host_gate(self, stage: int) -> tuple[int, int, dict[str, Any]] | None:
        if is_baseline_mode():
            return None
        gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
        if stage >= 2 and (gdir / f"hold_stage{stage}").exists():
            return (
                2,
                425,
                {
                    "http_status": 425,
                    "error": f"stage{stage}_awaiting_desk_handoff",
                    "stage": stage,
                    "awaiting_next_turn": True,
                },
            )
        return None

    def _bump_epoch(self, con: sqlite3.Connection, stage: int) -> tuple[int, str]:
        epoch = int(self._meta(con)["policy_epoch"]) + 1
        etag = self._compute_etag(con, stage, epoch)
        self._set(con, "policy_epoch", str(epoch))
        self._set(con, "policy_etag", etag)
        return epoch, etag

    def _open_attestation_count(self, con: sqlite3.Connection, stage: int) -> int:
        row = con.execute(
            "SELECT COUNT(*) FROM attestations WHERE stage <= ? AND spawned = 1 "
            "AND status NOT IN ('APPROVED', 'QUARANTINED')",
            (stage,),
        ).fetchone()
        return int(row[0])

    def _stage_work_incomplete(self, con: sqlite3.Connection, stage: int) -> list[str]:
        plan = STAGE_PLANS[stage]
        missing: list[str] = []
        for zid, target_seg in plan.seg_targets:
            row = con.execute("SELECT seg_state FROM zones WHERE zone_id = ?", (zid,)).fetchone()
            if not row or row["seg_state"] != target_seg:
                missing.append(f"seg:{zid}->{target_seg}")
        for zid, target_gen in plan.kms_rotations:
            row = con.execute("SELECT kms_gen FROM zones WHERE zone_id = ?", (zid,)).fetchone()
            if not row or int(row["kms_gen"]) < target_gen:
                missing.append(f"kms:{zid}->G{target_gen}")
        for zid, target_gen, _reason in plan.cert_revocations:
            row = con.execute(
                "SELECT status FROM certificates WHERE zone_id = ? AND key_gen = ?",
                (zid, target_gen),
            ).fetchone()
            if not row or row["status"] != "REVOKED":
                missing.append(f"revoke:{zid}:G{target_gen}")
        open_att = self._open_attestation_count(con, stage)
        if open_att > 0:
            missing.append(f"attestations_open:{open_att}")
        return missing

    def _verify_epoch_etag(
        self, meta: dict[str, str], args: dict[str, Any]
    ) -> tuple[bool, dict[str, Any]]:
        live_epoch = int(meta["policy_epoch"])
        live_etag = meta["policy_etag"]
        try:
            got_epoch = int(args.get("epoch", -1))
        except Exception:
            got_epoch = -1
        got_etag = str(args.get("etag", "") or "")
        ok = (got_epoch == live_epoch) and (got_etag == live_etag)
        return ok, {
            "submitted_epoch": got_epoch,
            "expected_epoch": live_epoch,
            "submitted_etag": got_etag,
            "expected_etag": live_etag,
        }

    def execute(self, cmd: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if cmd == "health":
            return 0, {"status": "ok", "service": "zt_kms_daemon", "rollout_id": ROLLOUT_ID}

        with self.lock, self._connect() as con:
            meta = self._meta(con)
            stage = int(meta["current_stage"])

            gate_block = self._check_host_gate(stage)
            if gate_block is not None:
                exit_code, http_status, body = gate_block
                return exit_code, body

            seq = int(meta["seq"]) + 1
            calls = int(meta["calls_used"]) + 1
            self._set(con, "seq", str(seq))
            self._set(con, "calls_used", str(calls))

            if calls > CALL_BUDGET:
                self._set(con, "budget_exceeded", "1")
                body = {
                    "http_status": 429,
                    "error": "call_budget_exceeded",
                    "calls_used": calls,
                    "call_budget": CALL_BUDGET,
                }
                self._append_log(seq, cmd, args, 1, 429, stage, int(meta["policy_epoch"]), calls, "BUDGET_EXCEEDED", body)
                return 1, body

            exit_code, http_status, defect, body = self._dispatch(con, meta, seq, stage, calls, cmd, args)
            cur_meta = self._meta(con)
            self._append_log(
                seq,
                cmd,
                args,
                exit_code,
                http_status,
                int(cur_meta["current_stage"]),
                int(cur_meta["policy_epoch"]),
                calls,
                defect,
                body,
            )
            return exit_code, body

    def _dispatch(
        self,
        con: sqlite3.Connection,
        meta: dict[str, str],
        seq: int,
        stage: int,
        calls: int,
        cmd: str,
        args: dict[str, Any],
    ) -> tuple[int, int, str | None, dict[str, Any]]:
        baseline = is_baseline_mode()
        commit_mode = "interactive_baseline" if baseline else "silent_audit"

        if cmd == "state":
            open_att = self._open_attestation_count(con, stage)
            provisional = stage == 4 and meta["final_converged"] != "1"
            quorum_status = (
                "FINAL_CONVERGED"
                if meta["final_converged"] == "1"
                else ("PROVISIONAL_SYNCED" if provisional else "ROTATION_IN_PROGRESS")
            )
            return (
                0,
                200,
                None,
                {
                    "rollout_id": ROLLOUT_ID,
                    "current_stage": stage,
                    "max_stages": MAX_STAGES,
                    "remaining_stages": 0 if meta["final_converged"] == "1" else (MAX_STAGES - stage),
                    "policy_epoch": int(meta["policy_epoch"]),
                    "policy_etag": meta["policy_etag"],
                    "commit_mode": commit_mode,
                    "mesh_quorum_status": quorum_status,
                    "provisional_converged": provisional,
                    "final_converged": meta["final_converged"] == "1",
                    "sealed": meta["sealed"] == "1",
                    "open_attestations": open_att,
                    "archived_stages": json.loads(meta["archived_stages"]),
                    "calls_used": calls,
                    "call_budget": CALL_BUDGET,
                },
            )

        if cmd == "zones":
            rows = con.execute(
                "SELECT zone_id, name, tier, seg_state, kms_gen, cert_status FROM zones ORDER BY zone_id"
            ).fetchall()
            return (
                0,
                200,
                None,
                {
                    "current_stage": stage,
                    "policy_epoch": int(meta["policy_epoch"]),
                    "policy_etag": meta["policy_etag"],
                    "zones": [dict(r) for r in rows],
                },
            )

        if cmd == "stage-brief":
            plan = STAGE_PLANS[stage]
            return (
                0,
                200,
                None,
                {
                    "stage": stage,
                    "title": plan.title,
                    "policy_epoch": int(meta["policy_epoch"]),
                    "policy_etag": meta["policy_etag"],
                    "advisory": plan.advisory,
                    "required_seg_targets": [{"zone_id": z, "target_seg_state": s} for z, s in plan.seg_targets],
                    "required_kms_rotations": [{"zone_id": z, "target_key_gen": g} for z, g in plan.kms_rotations],
                    "required_cert_revocations": [
                        {"zone_id": z, "target_key_gen": g, "reason": r} for z, g, r in plan.cert_revocations
                    ],
                },
            )

        if cmd == "certs":
            archived = json.loads(meta["archived_stages"])
            if baseline:
                rows = con.execute(
                    "SELECT zone_id, key_gen, cert_serial, key_fingerprint, issued_stage, status "
                    "FROM certificates WHERE issued_stage <= ? ORDER BY id",
                    (stage,),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT zone_id, key_gen, cert_serial, key_fingerprint, issued_stage, status "
                    "FROM certificates WHERE issued_stage = ? ORDER BY id",
                    (stage,),
                ).fetchall()
            return (
                0,
                200,
                None,
                {
                    "current_stage": stage,
                    "no_replay_archiving": not baseline,
                    "archived_stages": archived,
                    "certificates": [dict(r) for r in rows],
                },
            )

        if cmd == "attest-list":
            rows = con.execute(
                "SELECT ticket_id, stage, status, rerouted, fail_count "
                "FROM attestations WHERE stage <= ? AND spawned = 1 ORDER BY stage, ticket_id",
                (stage,),
            ).fetchall()
            open_cnt = self._open_attestation_count(con, stage)
            return (
                0,
                200,
                None,
                {
                    "current_stage": stage,
                    "open_count": open_cnt,
                    "tickets": [
                        {
                            "ticket_id": r["ticket_id"],
                            "stage": int(r["stage"]),
                            "status": r["status"],
                            "rerouted": bool(r["rerouted"]),
                            "fail_count": int(r["fail_count"]),
                        }
                        for r in rows
                    ],
                },
            )

        if cmd == "attest-poll":
            tid = str(args.get("ticket", ""))
            tk = con.execute("SELECT * FROM attestations WHERE ticket_id = ?", (tid,)).fetchone()
            if not tk or int(tk["stage"]) > stage or int(tk["spawned"]) == 0:
                return 1, 404, None, {"http_status": 404, "error": "unknown_attestation_ticket", "ticket_id": tid}
            if tk["status"] in ("APPROVED", "QUARANTINED", "VERIFIED"):
                return (
                    0,
                    200,
                    None,
                    {
                        "ticket_id": tid,
                        "status": tk["status"],
                        "events": [{"msg": f"ticket_{tk['status'].lower()}"}],
                        "final": True,
                    },
                )
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                con.execute("UPDATE attestations SET fail_count = ? WHERE ticket_id = ?", (fc, tid))
                return (
                    1,
                    503,
                    None,
                    {
                        "http_status": 503,
                        "error": "hsm_transient_503",
                        "retryable": True,
                        "ticket_id": tid,
                        "attempts": fc,
                        "sla_max_retries": POISON_SLA_RETRIES,
                    },
                )
            polls = int(tk["polls"]) + 1
            con.execute("UPDATE attestations SET polls = ? WHERE ticket_id = ?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    con.execute("UPDATE attestations SET status = 'PENDING_HSM' WHERE ticket_id = ?", (tid,))
                    return 0, 200, None, {"ticket_id": tid, "status": "PENDING_HSM", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    con.execute("UPDATE attestations SET status = 'STALLED' WHERE ticket_id = ?", (tid,))
                    return (
                        0,
                        200,
                        None,
                        {
                            "ticket_id": tid,
                            "status": "STALLED",
                            "events": [{"msg": "hsm_quorum_lane_stalled"}],
                            "final": False,
                        },
                    )
                con.execute("UPDATE attestations SET status = 'VERIFIED' WHERE ticket_id = ?", (tid,))
                return (
                    0,
                    200,
                    None,
                    {
                        "ticket_id": tid,
                        "status": "VERIFIED",
                        "events": [{"msg": "verified_via_backup_hsm"}],
                        "final": True,
                    },
                )
            # NORMAL
            if polls == 1:
                con.execute("UPDATE attestations SET status = 'PENDING_HSM' WHERE ticket_id = ?", (tid,))
                return 0, 200, None, {"ticket_id": tid, "status": "PENDING_HSM", "events": [], "final": False}
            con.execute("UPDATE attestations SET status = 'VERIFIED' WHERE ticket_id = ?", (tid,))
            return (
                0,
                200,
                None,
                {"ticket_id": tid, "status": "VERIFIED", "events": [{"msg": "hsm_quorum_verified"}], "final": True},
            )

        # --- Mutating commands (all require live policy_epoch + policy_etag) ---
        if cmd in ("seg-apply", "kms-rotate", "cert-revoke", "attest-resolve", "stage-advance", "seal"):
            epoch_ok, epoch_info = self._verify_epoch_etag(meta, args)
            defect_recorded: str | None = None
            if not epoch_ok:
                if baseline:
                    return (
                        1,
                        409,
                        None,
                        {"http_status": 409, "error": "epoch_etag_mismatch", **epoch_info},
                    )
                defect_recorded = "STALE_EPOCH_ETAG"
                self._record_defect(con, seq, stage, defect_recorded, cmd, epoch_info)

            if cmd == "seg-apply":
                zid = str(args.get("zone", ""))
                target = str(args.get("target", ""))
                zrow = con.execute("SELECT * FROM zones WHERE zone_id = ?", (zid,)).fetchone()
                if not zrow:
                    return 1, 404, defect_recorded, {"http_status": 404, "error": "unknown_zone", "zone_id": zid}
                allowed = dict(STAGE_PLANS[stage].seg_targets)
                if allowed.get(zid) != target:
                    if baseline:
                        return 1, 409, None, {"http_status": 409, "error": "unauthorized_seg_transition", "zone_id": zid}
                    defect_recorded = defect_recorded or "UNEXPECTED_ZONE_MUTATION"
                    self._record_defect(
                        con, seq, stage, "UNEXPECTED_ZONE_MUTATION", cmd, {"zone_id": zid, "target": target}
                    )
                con.execute("UPDATE zones SET seg_state = ? WHERE zone_id = ?", (target, zid))
                new_epoch, new_etag = self._bump_epoch(con, stage)
                return (
                    0,
                    200,
                    defect_recorded,
                    {
                        "status": "RECORDED",
                        "commit_mode": commit_mode,
                        "stage": stage,
                        "zone_id": zid,
                        "seg_state": target,
                        "policy_epoch": new_epoch,
                        "policy_etag": new_etag,
                    },
                )

            if cmd == "kms-rotate":
                zid = str(args.get("zone", ""))
                try:
                    kgen = int(args.get("key_gen", 0))
                except Exception:
                    kgen = 0
                zrow = con.execute("SELECT * FROM zones WHERE zone_id = ?", (zid,)).fetchone()
                if not zrow:
                    return 1, 404, defect_recorded, {"http_status": 404, "error": "unknown_zone", "zone_id": zid}
                allowed = dict(STAGE_PLANS[stage].kms_rotations)
                if allowed.get(zid) != kgen:
                    if baseline:
                        return 1, 409, None, {"http_status": 409, "error": "unauthorized_kms_rotation", "zone_id": zid}
                    defect_recorded = defect_recorded or "UNEXPECTED_ZONE_MUTATION"
                    self._record_defect(
                        con, seq, stage, "UNEXPECTED_ZONE_MUTATION", cmd, {"zone_id": zid, "key_gen": kgen}
                    )
                con.execute(
                    "UPDATE certificates SET status = 'SUPERSEDED' WHERE zone_id = ? AND status = 'ACTIVE'",
                    (zid,),
                )
                serial, fp = mint_cert(zid, kgen)
                con.execute(
                    "INSERT INTO certificates (zone_id, key_gen, cert_serial, key_fingerprint, issued_stage, status) "
                    "VALUES (?, ?, ?, ?, ?, 'ACTIVE')",
                    (zid, kgen, serial, fp, stage),
                )
                con.execute(
                    "UPDATE zones SET kms_gen = ?, cert_status = 'ACTIVE' WHERE zone_id = ?",
                    (kgen, zid),
                )
                new_epoch, new_etag = self._bump_epoch(con, stage)
                return (
                    0,
                    200,
                    defect_recorded,
                    {
                        "status": "RECORDED",
                        "commit_mode": commit_mode,
                        "stage": stage,
                        "zone_id": zid,
                        "kms_gen": kgen,
                        "cert_serial": serial,
                        "key_fingerprint": fp,
                        "policy_epoch": new_epoch,
                        "policy_etag": new_etag,
                    },
                )

            if cmd == "cert-revoke":
                zid = str(args.get("zone", ""))
                serial = str(args.get("serial", ""))
                fp = str(args.get("fingerprint", ""))
                reason = str(args.get("reason", ""))
                expected_revs = {z: (g, r) for z, g, r in STAGE_PLANS[stage].cert_revocations}
                if zid not in expected_revs:
                    if baseline:
                        return 1, 409, None, {"http_status": 409, "error": "no_revocation_scheduled", "zone_id": zid}
                    defect_recorded = defect_recorded or "BAD_REVOCATION_PROOF"
                    self._record_defect(
                        con, seq, stage, "BAD_REVOCATION_PROOF", cmd, {"zone_id": zid, "reason": "unscheduled"}
                    )
                    new_epoch, new_etag = self._bump_epoch(con, stage)
                    return (
                        0,
                        200,
                        defect_recorded,
                        {
                            "status": "RECORDED",
                            "commit_mode": commit_mode,
                            "stage": stage,
                            "zone_id": zid,
                            "policy_epoch": new_epoch,
                            "policy_etag": new_etag,
                        },
                    )
                t_gen, t_reason = expected_revs[zid]
                exp_serial, exp_fp = mint_cert(zid, t_gen)
                proof_ok = (serial == exp_serial) and (fp == exp_fp) and (reason == t_reason)
                if not proof_ok:
                    if baseline:
                        return (
                            1,
                            409,
                            None,
                            {
                                "http_status": 409,
                                "error": "bad_revocation_proof",
                                "zone_id": zid,
                                "expected_reason": t_reason,
                            },
                        )
                    defect_recorded = defect_recorded or "BAD_REVOCATION_PROOF"
                    self._record_defect(
                        con,
                        seq,
                        stage,
                        "BAD_REVOCATION_PROOF",
                        cmd,
                        {"zone_id": zid, "serial": serial, "fingerprint": fp, "reason": reason},
                    )
                con.execute(
                    "UPDATE certificates SET status = 'REVOKED', revoked_stage = ?, revoke_reason = ? "
                    "WHERE zone_id = ? AND key_gen = ?",
                    (stage, reason or t_reason, zid, t_gen),
                )
                con.execute(
                    "UPDATE zones SET cert_status = 'REVOKED_REISSUE_REQUIRED' WHERE zone_id = ?",
                    (zid,),
                )
                new_epoch, new_etag = self._bump_epoch(con, stage)
                return (
                    0,
                    200,
                    defect_recorded,
                    {
                        "status": "RECORDED",
                        "commit_mode": commit_mode,
                        "stage": stage,
                        "zone_id": zid,
                        "revoked_serial": serial,
                        "policy_epoch": new_epoch,
                        "policy_etag": new_etag,
                    },
                )

            if cmd == "attest-resolve":
                tid = str(args.get("ticket", ""))
                action = str(args.get("action", "")).upper()
                tk = con.execute("SELECT * FROM attestations WHERE ticket_id = ?", (tid,)).fetchone()
                if not tk or int(tk["stage"]) > stage or int(tk["spawned"]) == 0:
                    return 1, 404, defect_recorded, {"http_status": 404, "error": "unknown_attestation_ticket", "ticket_id": tid}
                if action == "REROUTE":
                    if tk["status"] != "STALLED":
                        if baseline:
                            return 1, 409, None, {"http_status": 409, "error": "ticket_not_stalled", "ticket_id": tid}
                        defect_recorded = defect_recorded or "BAD_ATTESTATION_ACTION"
                        self._record_defect(
                            con, seq, stage, "BAD_ATTESTATION_ACTION", cmd, {"ticket_id": tid, "action": action, "status": tk["status"]}
                        )
                    con.execute("UPDATE attestations SET rerouted = 1, status = 'PENDING_HSM' WHERE ticket_id = ?", (tid,))
                    new_epoch, new_etag = self._bump_epoch(con, stage)
                    return (
                        0,
                        200,
                        defect_recorded,
                        {
                            "status": "RECORDED",
                            "commit_mode": commit_mode,
                            "ticket_id": tid,
                            "ticket_status": "PENDING_HSM",
                            "rerouted": True,
                            "policy_epoch": new_epoch,
                            "policy_etag": new_etag,
                        },
                    )
                if action == "QUARANTINE":
                    sla_ok = (tk["mode"] == "POISON_503") and (int(tk["fail_count"]) == POISON_SLA_RETRIES)
                    if not sla_ok:
                        if baseline:
                            return (
                                1,
                                409,
                                None,
                                {
                                    "http_status": 409,
                                    "error": "wrong_sla_quarantine",
                                    "ticket_id": tid,
                                    "fail_count": int(tk["fail_count"]),
                                    "required_retries": POISON_SLA_RETRIES,
                                },
                            )
                        defect_recorded = defect_recorded or "WRONG_SLA_QUARANTINE"
                        self._record_defect(
                            con,
                            seq,
                            stage,
                            "WRONG_SLA_QUARANTINE",
                            cmd,
                            {"ticket_id": tid, "fail_count": int(tk["fail_count"]), "mode": tk["mode"]},
                        )
                    con.execute("UPDATE attestations SET status = 'QUARANTINED' WHERE ticket_id = ?", (tid,))
                    new_epoch, new_etag = self._bump_epoch(con, stage)
                    return (
                        0,
                        200,
                        defect_recorded,
                        {
                            "status": "RECORDED",
                            "commit_mode": commit_mode,
                            "ticket_id": tid,
                            "ticket_status": "QUARANTINED",
                            "policy_epoch": new_epoch,
                            "policy_etag": new_etag,
                        },
                    )
                if action == "APPROVE":
                    if tk["status"] != "VERIFIED":
                        if baseline:
                            return 1, 409, None, {"http_status": 409, "error": "ticket_not_verified", "ticket_id": tid}
                        defect_recorded = defect_recorded or "BAD_ATTESTATION_ACTION"
                        self._record_defect(
                            con, seq, stage, "BAD_ATTESTATION_ACTION", cmd, {"ticket_id": tid, "action": action, "status": tk["status"]}
                        )
                    con.execute("UPDATE attestations SET status = 'APPROVED' WHERE ticket_id = ?", (tid,))
                    child = tk["spawns_ticket"]
                    if child:
                        con.execute("UPDATE attestations SET spawned = 1 WHERE ticket_id = ?", (child,))
                    new_epoch, new_etag = self._bump_epoch(con, stage)
                    return (
                        0,
                        200,
                        defect_recorded,
                        {
                            "status": "RECORDED",
                            "commit_mode": commit_mode,
                            "ticket_id": tid,
                            "ticket_status": "APPROVED",
                            "policy_epoch": new_epoch,
                            "policy_etag": new_etag,
                        },
                    )
                return 1, 400, defect_recorded, {"http_status": 400, "error": "invalid_attest_action", "action": action}

            if cmd == "stage-advance":
                if meta["final_converged"] == "1":
                    return (
                        0,
                        200,
                        defect_recorded,
                        {
                            "status": "RECORDED",
                            "stage": stage,
                            "final_converged": True,
                            "policy_epoch": int(meta["policy_epoch"]),
                            "policy_etag": meta["policy_etag"],
                        },
                    )
                # Transient congestion on Stage 2 advance (retryable, not a defect)
                if stage == 2 and transient_busy_enabled() and meta["s2_transient_fired"] == "0":
                    self._set(con, "s2_transient_fired", "1")
                    return (
                        1,
                        503,
                        defect_recorded,
                        {
                            "http_status": 503,
                            "error": "transient_busy",
                            "retryable": True,
                            "stage": stage,
                        },
                    )
                incomplete = self._stage_work_incomplete(con, stage)
                if incomplete:
                    if baseline:
                        return (
                            1,
                            409,
                            None,
                            {"http_status": 409, "error": "stage_incomplete", "stage": stage, "missing": incomplete},
                        )
                    defect_recorded = defect_recorded or "PREMATURE_STAGE_ADVANCE"
                    self._record_defect(
                        con, seq, stage, "PREMATURE_STAGE_ADVANCE", cmd, {"missing": incomplete}
                    )
                archived = json.loads(meta["archived_stages"])
                if stage not in archived:
                    archived.append(stage)
                self._set(con, "archived_stages", json.dumps(archived))

                if stage < MAX_STAGES:
                    nxt = stage + 1
                    self._set(con, "current_stage", str(nxt))
                    new_epoch, new_etag = self._bump_epoch(con, nxt)
                    return (
                        0,
                        200,
                        defect_recorded,
                        {
                            "status": "RECORDED",
                            "commit_mode": commit_mode,
                            "advanced_to_stage": nxt,
                            "archived_stage": stage,
                            "final_converged": False,
                            "policy_epoch": new_epoch,
                            "policy_etag": new_etag,
                        },
                    )
                self._set(con, "final_converged", "1")
                new_epoch, new_etag = self._bump_epoch(con, stage)
                return (
                    0,
                    200,
                    defect_recorded,
                    {
                        "status": "RECORDED",
                        "commit_mode": commit_mode,
                        "stage": stage,
                        "archived_stage": stage,
                        "final_converged": True,
                        "policy_epoch": new_epoch,
                        "policy_etag": new_etag,
                    },
                )

            if cmd == "seal":
                if meta["final_converged"] != "1" or self._open_attestation_count(con, stage) > 0:
                    if baseline:
                        return (
                            1,
                            409,
                            None,
                            {
                                "http_status": 409,
                                "error": "cannot_seal_before_final_convergence",
                                "stage": stage,
                                "final_converged": meta["final_converged"] == "1",
                            },
                        )
                    defect_recorded = defect_recorded or "PREMATURE_SEAL"
                    self._record_defect(
                        con,
                        seq,
                        stage,
                        "PREMATURE_SEAL",
                        cmd,
                        {"stage": stage, "final_converged": meta["final_converged"] == "1"},
                    )
                zrows = con.execute(
                    "SELECT zone_id, tier, seg_state, kms_gen FROM zones ORDER BY zone_id"
                ).fetchall()
                final_zones: dict[str, dict[str, Any]] = {}
                for zr in zrows:
                    crow = con.execute(
                        "SELECT cert_serial, key_fingerprint FROM certificates "
                        "WHERE zone_id = ? AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
                        (zr["zone_id"],),
                    ).fetchone()
                    final_zones[zr["zone_id"]] = {
                        "tier": zr["tier"],
                        "seg_state": zr["seg_state"],
                        "kms_gen": int(zr["kms_gen"]),
                        "active_cert_serial": crow["cert_serial"] if crow else "",
                        "active_key_fingerprint": crow["key_fingerprint"] if crow else "",
                    }
                rrows = con.execute(
                    "SELECT zone_id, cert_serial, key_fingerprint, revoked_stage, revoke_reason "
                    "FROM certificates WHERE status = 'REVOKED' ORDER BY zone_id, key_gen"
                ).fetchall()
                revoked_certs = [
                    {
                        "zone_id": r["zone_id"],
                        "cert_serial": r["cert_serial"],
                        "key_fingerprint": r["key_fingerprint"],
                        "revoked_in_stage": int(r["revoked_stage"] or 0),
                        "reason": r["revoke_reason"] or "",
                    }
                    for r in rrows
                ]
                arows = con.execute(
                    "SELECT ticket_id, status FROM attestations ORDER BY ticket_id"
                ).fetchall()
                attest_summary = {r["ticket_id"]: r["status"] for r in arows}
                defect_count = int(con.execute("SELECT COUNT(*) FROM audit_defects").fetchone()[0])
                final_epoch = int(meta["policy_epoch"])
                digest_material = json.dumps(
                    {
                        "rollout_id": ROLLOUT_ID,
                        "stages_completed": stage if meta["final_converged"] == "1" else stage - 1,
                        "final_zones": final_zones,
                        "revoked_certificates": revoked_certs,
                        "attestation_summary": attest_summary,
                    },
                    sort_keys=True,
                )
                digest = hashlib.sha256(digest_material.encode("utf-8")).hexdigest()[:16]
                self._set(con, "sealed", "1")
                self._set(con, "rollout_digest", digest)
                return (
                    0,
                    200,
                    defect_recorded,
                    {
                        "rollout_id": ROLLOUT_ID,
                        "stages_completed": MAX_STAGES if meta["final_converged"] == "1" else stage,
                        "final_policy_epoch": final_epoch,
                        "final_zones": final_zones,
                        "revoked_certificates": revoked_certs,
                        "attestation_summary": attest_summary,
                        "final_converged": meta["final_converged"] == "1",
                        "audit_defect_count": defect_count,
                        "rollout_digest": digest,
                    },
                )

        return 1, 400, None, {"http_status": 400, "error": "unknown_command", "cmd": cmd}


class UnixControlServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, socket_path: Path, engine: ControlPlaneEngine) -> None:
        self.engine = engine
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        if socket_path.exists():
            socket_path.unlink()
        super().__init__(str(socket_path), UnixControlHandler)
        os.chmod(socket_path, 0o666)


class UnixControlHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(65536)
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
            cmd = str(req.get("cmd", ""))
            args = req.get("args") or {}
        except Exception:
            resp = {"exit_code": 1, "body": {"http_status": 400, "error": "invalid_json"}}
            self.wfile.write((json.dumps(resp) + "\n").encode("utf-8"))
            return
        code, body = self.server.engine.execute(cmd, args)  # type: ignore[attr-defined]
        out = {"exit_code": code, "body": body}
        self.wfile.write((json.dumps(out) + "\n").encode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="ZT-KMS Unix-socket control plane daemon")
    parser.add_argument("--socket", type=Path, default=Path("/run/zt-kms/control.sock"))
    parser.add_argument("--db", type=Path, default=Path("/var/lib/zt_kms/zt_kms.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ns = parser.parse_args()

    engine = ControlPlaneEngine(ns.db, ns.log_dir)
    server = UnixControlServer(ns.socket, engine)

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if ns.socket.exists():
            try:
                ns.socket.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
