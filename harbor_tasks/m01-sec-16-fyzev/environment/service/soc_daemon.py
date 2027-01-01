#!/usr/bin/env python3
"""Privileged Unix-socket daemon for m01-sec-16-fyzev (Enterprise SOC Triage & Epoch/ETag Drift)."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import signal
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

SHIFT_ID = "SOC-SHIFT-2026-W48-NIGHT"
TOTAL_CAPACITY = 110
MAX_WAVES = 4
CALL_BUDGET = 60
INITIAL_EPOCH = 101
EPOCH_STRIDE = 100

SEED_PODS: tuple[tuple[str, str, int, int], ...] = (
    ("SOC-APAC-SINGAPORE", "Singapore", 10, 16),
    ("SOC-APAC-TOKYO", "Tokyo", 14, 14),
    ("SOC-EU-FRANKFURT", "Frankfurt", 14, 14),
    ("SOC-EU-LONDON", "London", 16, 16),
    ("SOC-LATAM-SAOPAULO", "Sao Paulo", 10, 15),
    ("SOC-MEA-DUBAI", "Dubai", 12, 16),
    ("SOC-NA-EAST", "New York", 18, 18),
    ("SOC-NA-WEST", "San Jose", 16, 16),
)

SEED_BULLETINS: tuple[tuple[int, str, str, str, int], ...] = (
    (1, "FP-W1-01", "SOC-NA-EAST", "SIEM-RULE-4012", 3),
    (1, "FP-W1-02", "SOC-NA-WEST", "SIEM-RULE-4089", 3),
    (2, "FP-W2-01", "SOC-EU-LONDON", "SIEM-RULE-5110", 4),
    (2, "FP-W2-02", "SOC-EU-FRANKFURT", "SIEM-RULE-5144", 3),
    (3, "FP-W3-01", "SOC-APAC-TOKYO", "SIEM-RULE-6021", 3),
    (3, "FP-W3-02", "SOC-NA-EAST", "SIEM-RULE-6088", 2),
    (3, "FP-W3-03", "SOC-EU-LONDON", "SIEM-RULE-6104", 1),
    (4, "FP-W4-01", "SOC-APAC-SINGAPORE", "SIEM-RULE-7055", 3),
)

SEED_REVOCATIONS: tuple[tuple[str, int, str, str, str, int, str], ...] = (
    ("REV-W3-01", 3, "FP-W1-02", "SOC-NA-WEST", "SIEM-RULE-4089", 3, "true_positive_evasion_detected"),
    ("REV-W4-01", 4, "FP-W2-02", "SOC-EU-FRANKFURT", "SIEM-RULE-5144", 3, "retroactive_ioc_match"),
)

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS soc_meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS soc_pods (
    pod_id TEXT PRIMARY KEY,
    city TEXT NOT NULL,
    analyst_capacity INTEGER NOT NULL,
    active_alerts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fp_bulletins (
    fp_id TEXT PRIMARY KEY,
    wave_num INTEGER NOT NULL,
    source_pod TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    dismissed_alerts INTEGER NOT NULL,
    unlocked INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING'
);
CREATE TABLE IF NOT EXISTS revocation_directives (
    revocation_id TEXT PRIMARY KEY,
    wave_num INTEGER NOT NULL,
    fp_id TEXT NOT NULL,
    expected_source_pod TEXT NOT NULL,
    expected_rule_id TEXT NOT NULL,
    expected_alerts INTEGER NOT NULL,
    reason TEXT NOT NULL,
    unlocked INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    submitted_source_pod TEXT,
    submitted_rule_id TEXT,
    submitted_alerts INTEGER
);
CREATE TABLE IF NOT EXISTS capacity_reassignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wave_num INTEGER NOT NULL,
    fp_id TEXT NOT NULL,
    from_pod TEXT NOT NULL,
    to_pod TEXT NOT NULL,
    slots INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_violations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seq INTEGER NOT NULL,
    wave_num INTEGER NOT NULL,
    action TEXT NOT NULL,
    code TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""


@dataclasses.dataclass(frozen=True)
class RuntimeControls:
    gate_dir: Path
    single_stage: bool
    no_replay: bool
    silent_commit: bool

    @classmethod
    def from_env(cls) -> "RuntimeControls":
        return cls(
            gate_dir=Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")),
            single_stage=os.environ.get("HOP_M01_SINGLE_STAGE", "0") == "1",
            no_replay=os.environ.get("HOP_M01_NO_REPLAY", "1") != "0",
            silent_commit=os.environ.get("HOP_M01_SILENT_COMMIT", "1") != "0",
        )


class TriageLedgerEngine:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_log = self.log_dir / "soc_audit.jsonl"
        self._guard = threading.Lock()
        self._seq = 0
        self._bootstrap()
        self._routes: dict[str, Callable[[sqlite3.Connection, dict[str, str], dict[str, Any], RuntimeControls, int], tuple[int, dict[str, Any], dict[str, Any], bool]]] = {
            "shift-info": self._op_shift_info,
            "pods": self._op_pods,
            "fp-queue": self._op_fp_queue,
            "fp-history": self._op_fp_history,
            "revocations": self._op_revocations,
            "revoke-fp": self._op_revoke_fp,
            "dismiss-fp": self._op_dismiss_fp,
            "reassign-capacity": self._op_reassign_capacity,
            "advance": self._op_advance,
            "verify-queue": self._op_verify_queue,
            "close-shift": self._op_close_shift,
        }

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_DDL)
            existing = conn.execute("SELECT COUNT(*) FROM soc_meta").fetchone()[0]
            if existing == 0:
                conn.executemany(
                    "INSERT INTO soc_pods(pod_id, city, analyst_capacity, active_alerts) VALUES (?, ?, ?, ?)",
                    SEED_PODS,
                )
                for w, fid, pod, rule, cnt in SEED_BULLETINS:
                    conn.execute(
                        "INSERT INTO fp_bulletins(fp_id, wave_num, source_pod, rule_id, dismissed_alerts, unlocked, archived, status) "
                        "VALUES (?, ?, ?, ?, ?, ?, 0, 'PENDING')",
                        (fid, w, pod, rule, cnt, 1 if w == 1 else 0),
                    )
                for rid, w, fid, pod, rule, cnt, rsn in SEED_REVOCATIONS:
                    conn.execute(
                        "INSERT INTO revocation_directives(revocation_id, wave_num, fp_id, expected_source_pod, expected_rule_id, expected_alerts, reason, unlocked, status) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'PENDING')",
                        (rid, w, fid, pod, rule, cnt, rsn),
                    )
                init_meta = {
                    "shift_id": SHIFT_ID,
                    "current_wave": "1",
                    "max_waves": str(MAX_WAVES),
                    "epoch": str(INITIAL_EPOCH),
                    "state_etag": "",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "closed": "0",
                    "final_closed": "0",
                    "shift_digest": "",
                    "stage1_ready": "0",
                    "stage2_ready": "0",
                    "stage3_ready": "0",
                }
                conn.executemany("INSERT INTO soc_meta(k, v) VALUES (?, ?)", list(init_meta.items()))
                etag = self._compute_etag(conn, INITIAL_EPOCH, 1, False)
                conn.execute("UPDATE soc_meta SET v = ? WHERE k = 'state_etag'", (etag,))
                conn.commit()
            else:
                if self.audit_log.exists():
                    lines = [ln for ln in self.audit_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
                    self._seq = len(lines)

    @staticmethod
    def _read_meta(conn: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM soc_meta").fetchall()}

    @staticmethod
    def _put_meta(conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO soc_meta(k, v) VALUES (?, ?)", (key, val))

    def _compute_etag(self, conn: sqlite3.Connection, epoch: int, wave: int, converged: bool) -> str:
        pods = conn.execute(
            "SELECT pod_id, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id"
        ).fetchall()
        fps = conn.execute(
            "SELECT fp_id, status, archived FROM fp_bulletins ORDER BY fp_id"
        ).fetchall()
        revs = conn.execute(
            "SELECT revocation_id, status FROM revocation_directives ORDER BY revocation_id"
        ).fetchall()
        material = json.dumps(
            {
                "e": epoch,
                "w": wave,
                "c": converged,
                "p": [(r["pod_id"], int(r["analyst_capacity"]), int(r["active_alerts"])) for r in pods],
                "f": [(r["fp_id"], r["status"], int(r["archived"])) for r in fps],
                "r": [(r["revocation_id"], r["status"]) for r in revs],
            },
            separators=(",", ":"),
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]

    def _refresh_etag(self, conn: sqlite3.Connection) -> tuple[int, str]:
        meta = self._read_meta(conn)
        ep = int(meta["epoch"])
        wv = int(meta["current_wave"])
        cv = meta["converged"] == "1"
        tag = self._compute_etag(conn, ep, wv, cv)
        self._put_meta(conn, "state_etag", tag)
        return ep, tag

    def _record_violation(self, conn: sqlite3.Connection, seq: int, wave: int, action: str, code: str, detail: dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO audit_violations(seq, wave_num, action, code, detail) VALUES (?, ?, ?, ?, ?)",
            (seq, wave, action, code, json.dumps(detail, sort_keys=True)),
        )

    def _check_epoch_etag(
        self,
        conn: sqlite3.Connection,
        meta: dict[str, str],
        params: dict[str, Any],
        ctrl: RuntimeControls,
        seq: int,
        action: str,
    ) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
        cur_epoch = int(meta["epoch"])
        cur_etag = meta["state_etag"]
        raw_epoch = params.get("epoch")
        raw_etag = str(params.get("etag") or "").strip()
        try:
            got_epoch = int(raw_epoch) if raw_epoch is not None else -1
        except (TypeError, ValueError):
            got_epoch = -1

        if got_epoch == cur_epoch and raw_etag == cur_etag:
            return None

        mismatch = {
            "expected_epoch": cur_epoch,
            "got_epoch": got_epoch,
            "expected_etag": cur_etag,
            "got_etag": raw_etag,
        }
        if ctrl.silent_commit:
            self._record_violation(conn, seq, int(meta["current_wave"]), action, "STALE_EPOCH_ETAG", mismatch)
            return None
        return (
            409,
            {
                "error": "stale_epoch_or_etag",
                "current_epoch": cur_epoch,
                "current_etag": cur_etag,
                "got_epoch": got_epoch,
                "got_etag": raw_etag,
            },
            {"error": "stale_epoch_or_etag"},
        )

    def _pods_map(self, conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
        return {
            r["pod_id"]: {
                "analyst_capacity": int(r["analyst_capacity"]),
                "active_alerts": int(r["active_alerts"]),
            }
            for r in conn.execute("SELECT pod_id, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id").fetchall()
        }

    def _compute_digest(self, conn: sqlite3.Connection, final_epoch: int) -> str:
        pods = self._pods_map(conn)
        revs = [
            f"{r['revocation_id']}:{r['fp_id']}:{r['submitted_source_pod']}:{r['submitted_rule_id']}:{r['submitted_alerts']}"
            for r in conn.execute(
                "SELECT revocation_id, fp_id, submitted_source_pod, submitted_rule_id, submitted_alerts "
                "FROM revocation_directives WHERE status = 'APPLIED' ORDER BY revocation_id"
            ).fetchall()
        ]
        raw = (
            f"{SHIFT_ID}|{MAX_WAVES}|{final_epoch}|"
            + ",".join(f"{k}:{v['analyst_capacity']}:{v['active_alerts']}" for k, v in sorted(pods.items()))
            + "|"
            + ",".join(revs)
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _append_audit(self, entry: dict[str, Any]) -> None:
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def execute(self, action: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if action == "health":
            return 200, {"status": "ok", "shift_id": SHIFT_ID}

        ctrl = RuntimeControls.from_env()
        with self._guard:
            with self._connect() as conn:
                meta = self._read_meta(conn)
                wave = int(meta["current_wave"])
                self._seq += 1
                seq = self._seq
                calls = int(meta["calls_used"]) + 1

                if calls > CALL_BUDGET:
                    self._put_meta(conn, "calls_used", str(calls))
                    self._put_meta(conn, "budget_exceeded", "1")
                    conn.commit()
                    resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._append_audit(
                        {
                            "seq": seq,
                            "ts": round(time.time(), 3),
                            "action": action,
                            "params": params,
                            "status_code": 429,
                            "wave": wave,
                            "epoch": int(meta["epoch"]),
                            "calls_used": calls,
                            "detail": resp,
                        }
                    )
                    return 429, resp

                handler = self._routes.get(action)
                if handler is None:
                    self._put_meta(conn, "calls_used", str(calls))
                    conn.commit()
                    resp = {"error": "unknown_action", "action": action}
                    self._append_audit(
                        {
                            "seq": seq,
                            "ts": round(time.time(), 3),
                            "action": action,
                            "params": params,
                            "status_code": 400,
                            "wave": wave,
                            "epoch": int(meta["epoch"]),
                            "calls_used": calls,
                            "detail": resp,
                        }
                    )
                    return 400, resp

                status, payload, detail, charge_call = handler(conn, meta, params, ctrl, seq)
                final_calls = calls if charge_call else int(meta["calls_used"])
                if charge_call:
                    self._put_meta(conn, "calls_used", str(final_calls))
                conn.commit()
                new_meta = self._read_meta(conn)
                self._append_audit(
                    {
                        "seq": seq,
                        "ts": round(time.time(), 3),
                        "action": action,
                        "params": params,
                        "status_code": status,
                        "wave": wave,
                        "epoch": int(new_meta["epoch"]),
                        "calls_used": final_calls,
                        "detail": detail,
                    }
                )
                return status, payload

    def _op_shift_info(
        self, conn: sqlite3.Connection, meta: dict[str, str], _params: dict[str, Any], ctrl: RuntimeControls, _seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        wave = int(meta["current_wave"])
        imbalanced = int(conn.execute("SELECT COUNT(*) FROM soc_pods WHERE active_alerts != analyst_capacity").fetchone()[0])
        pending_fps = int(
            conn.execute("SELECT COUNT(*) FROM fp_bulletins WHERE wave_num = ? AND status != 'REASSIGNED'", (wave,)).fetchone()[0]
        )
        pending_revs = int(
            conn.execute("SELECT COUNT(*) FROM revocation_directives WHERE wave_num = ? AND status != 'APPLIED'", (wave,)).fetchone()[0]
        )
        payload = {
            "shift_id": SHIFT_ID,
            "current_wave": wave,
            "max_waves": MAX_WAVES,
            "epoch": int(meta["epoch"]),
            "state_etag": meta["state_etag"],
            "total_capacity": TOTAL_CAPACITY,
            "call_budget": CALL_BUDGET,
            "calls_used": int(meta["calls_used"]) + 1,
            "target_rule": "highest_overload_then_lexicographical_pod_id",
            "pending_revocations": pending_revs,
            "pending_fps": pending_fps,
            "imbalanced_pods": imbalanced,
            "provisional_balanced": imbalanced == 0,
            "converged": meta["converged"] == "1",
            "closed": meta["closed"] == "1",
            "silent_commit_mode": ctrl.silent_commit,
            "no_replay_mode": ctrl.no_replay,
        }
        return 200, payload, {"wave": wave, "epoch": int(meta["epoch"])}, True

    def _op_pods(
        self, conn: sqlite3.Connection, meta: dict[str, str], _params: dict[str, Any], _ctrl: RuntimeControls, _seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        wave = int(meta["current_wave"])
        pods = []
        for r in conn.execute("SELECT pod_id, city, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id").fetchall():
            cap = int(r["analyst_capacity"])
            alerts = int(r["active_alerts"])
            pods.append(
                {
                    "pod_id": r["pod_id"],
                    "city": r["city"],
                    "analyst_capacity": cap,
                    "active_alerts": alerts,
                    "overload": alerts - cap,
                }
            )
        return (
            200,
            {"wave": wave, "epoch": int(meta["epoch"]), "state_etag": meta["state_etag"], "pods": pods},
            {"wave": wave, "count": len(pods)},
            True,
        )

    def _op_fp_queue(
        self, conn: sqlite3.Connection, meta: dict[str, str], _params: dict[str, Any], _ctrl: RuntimeControls, _seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        wave = int(meta["current_wave"])
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT fp_id, wave_num, source_pod, rule_id, dismissed_alerts, status "
                "FROM fp_bulletins WHERE unlocked = 1 AND archived = 0 AND wave_num = ? ORDER BY fp_id",
                (wave,),
            ).fetchall()
        ]
        return (
            200,
            {"wave": wave, "epoch": int(meta["epoch"]), "state_etag": meta["state_etag"], "bulletins": rows},
            {"wave": wave, "count": len(rows)},
            True,
        )

    def _op_fp_history(
        self, conn: sqlite3.Connection, meta: dict[str, str], params: dict[str, Any], ctrl: RuntimeControls, _seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        wave = int(meta["current_wave"])
        req_wave = params.get("wave")
        if ctrl.no_replay:
            return (
                410,
                {
                    "error": "wave_archived_no_replay",
                    "current_wave": wave,
                    "requested_wave": req_wave,
                    "message": "Prior-wave bulletins are archived and cannot be replayed.",
                },
                {"error": "wave_archived_no_replay"},
                True,
            )
        if req_wave is not None:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT fp_id, wave_num, source_pod, rule_id, dismissed_alerts, status "
                    "FROM fp_bulletins WHERE wave_num = ? AND wave_num < ? ORDER BY fp_id",
                    (int(req_wave), wave),
                ).fetchall()
            ]
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT fp_id, wave_num, source_pod, rule_id, dismissed_alerts, status "
                    "FROM fp_bulletins WHERE wave_num < ? ORDER BY wave_num, fp_id",
                    (wave,),
                ).fetchall()
            ]
        return 200, {"current_wave": wave, "archived_bulletins": rows}, {"count": len(rows)}, True

    def _op_revocations(
        self, conn: sqlite3.Connection, meta: dict[str, str], _params: dict[str, Any], _ctrl: RuntimeControls, _seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        wave = int(meta["current_wave"])
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT revocation_id, wave_num, fp_id, reason, status "
                "FROM revocation_directives WHERE unlocked = 1 AND wave_num = ? ORDER BY revocation_id",
                (wave,),
            ).fetchall()
        ]
        return (
            200,
            {"wave": wave, "epoch": int(meta["epoch"]), "state_etag": meta["state_etag"], "revocations": rows},
            {"wave": wave, "count": len(rows)},
            True,
        )

    def _op_revoke_fp(
        self, conn: sqlite3.Connection, meta: dict[str, str], params: dict[str, Any], ctrl: RuntimeControls, seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        err = self._check_epoch_etag(conn, meta, params, ctrl, seq, "revoke-fp")
        if err is not None:
            return err[0], err[1], err[2], True

        wave = int(meta["current_wave"])
        rev_id = str(params.get("revocation") or "").strip()
        fp_id = str(params.get("fp") or "").strip()
        src_pod = str(params.get("source_pod") or "").strip()
        rule_id = str(params.get("rule_id") or "").strip()
        try:
            alerts = int(params.get("alerts", 0))
        except (TypeError, ValueError):
            alerts = 0

        row = conn.execute("SELECT * FROM revocation_directives WHERE revocation_id = ?", (rev_id,)).fetchone()
        if not row or int(row["unlocked"]) != 1 or int(row["wave_num"]) != wave:
            return 404, {"error": "revocation_not_available", "revocation_id": rev_id}, {"error": "not_available"}, True
        if row["status"] != "PENDING":
            return 409, {"error": "revocation_already_applied", "revocation_id": rev_id}, {"error": "duplicate"}, True

        mismatch_fields = {}
        if fp_id != row["fp_id"]:
            mismatch_fields["fp_id"] = {"expected": row["fp_id"], "got": fp_id}
        if src_pod != row["expected_source_pod"]:
            mismatch_fields["source_pod"] = {"expected": row["expected_source_pod"], "got": src_pod}
        if rule_id != row["expected_rule_id"]:
            mismatch_fields["rule_id"] = {"expected": row["expected_rule_id"], "got": rule_id}
        if alerts != int(row["expected_alerts"]):
            mismatch_fields["alerts"] = {"expected": int(row["expected_alerts"]), "got": alerts}

        if mismatch_fields:
            if not ctrl.silent_commit:
                return (
                    409,
                    {"error": "revocation_metadata_mismatch", "revocation_id": rev_id, "fields": list(mismatch_fields.keys())},
                    {"error": "revocation_mismatch"},
                    True,
                )
            self._record_violation(conn, seq, wave, "revoke-fp", "REVOCATION_MISMATCH", {"revocation_id": rev_id, "mismatches": mismatch_fields})

        pod_exists = conn.execute("SELECT pod_id FROM soc_pods WHERE pod_id = ?", (src_pod,)).fetchone()
        if pod_exists and alerts > 0:
            conn.execute("UPDATE soc_pods SET active_alerts = active_alerts + ? WHERE pod_id = ?", (alerts, src_pod))
        conn.execute(
            "UPDATE revocation_directives SET status = 'APPLIED', submitted_source_pod = ?, submitted_rule_id = ?, submitted_alerts = ? "
            "WHERE revocation_id = ?",
            (src_pod, rule_id, alerts, rev_id),
        )
        ep, tag = self._refresh_etag(conn)
        return (
            200,
            {
                "revocation_id": rev_id,
                "fp_id": fp_id,
                "source_pod": src_pod,
                "rule_id": rule_id,
                "restored_alerts": alerts,
                "status": "APPLIED",
                "epoch": ep,
                "state_etag": tag,
            },
            {"revocation_id": rev_id, "fp_id": fp_id, "source_pod": src_pod},
            True,
        )

    def _op_dismiss_fp(
        self, conn: sqlite3.Connection, meta: dict[str, str], params: dict[str, Any], ctrl: RuntimeControls, seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        err = self._check_epoch_etag(conn, meta, params, ctrl, seq, "dismiss-fp")
        if err is not None:
            return err[0], err[1], err[2], True

        wave = int(meta["current_wave"])
        pending_revs = int(
            conn.execute(
                "SELECT COUNT(*) FROM revocation_directives WHERE unlocked = 1 AND wave_num = ? AND status != 'APPLIED'",
                (wave,),
            ).fetchone()[0]
        )
        if pending_revs > 0:
            if not ctrl.silent_commit:
                return 409, {"error": "pending_revocations_must_be_applied_first", "pending_revocations": pending_revs}, {"error": "revocations_pending"}, True
            self._record_violation(conn, seq, wave, "dismiss-fp", "REVOCATION_ORDER_VIOLATION", {"pending_revocations": pending_revs})

        fid = str(params.get("fp") or "").strip()
        row = conn.execute("SELECT * FROM fp_bulletins WHERE fp_id = ?", (fid,)).fetchone()
        if not row or int(row["unlocked"]) != 1 or int(row["archived"]) != 0 or int(row["wave_num"]) != wave:
            return 404, {"error": "fp_not_available_in_current_wave", "fp_id": fid}, {"error": "not_available"}, True
        if row["status"] != "PENDING":
            return 409, {"error": "fp_already_processed", "fp_id": fid, "status": row["status"]}, {"error": "duplicate"}, True

        conn.execute("UPDATE fp_bulletins SET status = 'DISMISSED' WHERE fp_id = ?", (fid,))
        conn.execute(
            "UPDATE soc_pods SET active_alerts = active_alerts - ? WHERE pod_id = ?",
            (int(row["dismissed_alerts"]), row["source_pod"]),
        )
        ep, tag = self._refresh_etag(conn)
        pod = conn.execute("SELECT analyst_capacity, active_alerts FROM soc_pods WHERE pod_id = ?", (row["source_pod"],)).fetchone()
        return (
            200,
            {
                "fp_id": fid,
                "source_pod": row["source_pod"],
                "dismissed_alerts": int(row["dismissed_alerts"]),
                "status": "DISMISSED",
                "pod_analyst_capacity": int(pod["analyst_capacity"]),
                "pod_active_alerts": int(pod["active_alerts"]),
                "epoch": ep,
                "state_etag": tag,
            },
            {"fp_id": fid, "source_pod": row["source_pod"]},
            True,
        )

    def _op_reassign_capacity(
        self, conn: sqlite3.Connection, meta: dict[str, str], params: dict[str, Any], ctrl: RuntimeControls, seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        err = self._check_epoch_etag(conn, meta, params, ctrl, seq, "reassign-capacity")
        if err is not None:
            return err[0], err[1], err[2], True

        wave = int(meta["current_wave"])
        fid = str(params.get("fp") or "").strip()
        from_pod = str(params.get("from_pod") or "").strip()
        to_pod = str(params.get("to_pod") or "").strip()
        try:
            slots = int(params.get("slots", 0))
        except (TypeError, ValueError):
            slots = 0

        row = conn.execute("SELECT * FROM fp_bulletins WHERE fp_id = ?", (fid,)).fetchone()
        if not row or int(row["unlocked"]) != 1 or int(row["archived"]) != 0 or int(row["wave_num"]) != wave:
            return 404, {"error": "fp_not_available", "fp_id": fid}, {"error": "not_available"}, True
        if row["status"] != "DISMISSED":
            return 409, {"error": "must_dismiss_fp_first", "fp_id": fid, "status": row["status"]}, {"error": "wrong_state"}, True
        if from_pod != row["source_pod"]:
            return 400, {"error": "from_pod_mismatch", "expected": row["source_pod"], "got": from_pod}, {"error": "bad_from_pod"}, True
        if slots != int(row["dismissed_alerts"]):
            return 400, {"error": "slots_must_match_dismissed_alerts", "expected": int(row["dismissed_alerts"]), "got": slots}, {"error": "bad_slots"}, True
        dst_exists = conn.execute("SELECT pod_id FROM soc_pods WHERE pod_id = ?", (to_pod,)).fetchone()
        if not dst_exists:
            return 400, {"error": "unknown_target_pod", "to_pod": to_pod}, {"error": "unknown_target"}, True

        pending_fps = int(
            conn.execute("SELECT COUNT(*) FROM fp_bulletins WHERE wave_num = ? AND status = 'PENDING'", (wave,)).fetchone()[0]
        )
        if pending_fps > 0:
            if not ctrl.silent_commit:
                return 409, {"error": "must_dismiss_all_wave_fps_first", "pending_fps": pending_fps}, {"error": "dismiss_order"}, True
            self._record_violation(conn, seq, wave, "reassign-capacity", "DISMISS_BEFORE_REASSIGN_VIOLATION", {"fp_id": fid, "pending_fps": pending_fps})

        pods = conn.execute("SELECT pod_id, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id").fetchall()
        overloaded = [
            (int(p["active_alerts"]) - int(p["analyst_capacity"]), p["pod_id"])
            for p in pods
            if int(p["active_alerts"]) > int(p["analyst_capacity"])
        ]
        overloaded.sort(key=lambda x: (-x[0], x[1]))
        expected_to = overloaded[0][1] if overloaded else None
        if expected_to is None or to_pod != expected_to:
            if not ctrl.silent_commit:
                return (
                    409,
                    {"error": "target_policy_violation", "expected_to_pod": expected_to, "got": to_pod},
                    {"error": "bad_target"},
                    True,
                )
            self._record_violation(
                conn, seq, wave, "reassign-capacity", "TARGET_POLICY_VIOLATION",
                {"fp_id": fid, "expected_to_pod": expected_to, "got_to_pod": to_pod},
            )

        conn.execute("UPDATE soc_pods SET analyst_capacity = analyst_capacity - ? WHERE pod_id = ?", (slots, from_pod))
        conn.execute("UPDATE soc_pods SET analyst_capacity = analyst_capacity + ? WHERE pod_id = ?", (slots, to_pod))
        conn.execute("UPDATE fp_bulletins SET status = 'REASSIGNED' WHERE fp_id = ?", (fid,))
        conn.execute(
            "INSERT INTO capacity_reassignments(wave_num, fp_id, from_pod, to_pod, slots) VALUES (?, ?, ?, ?, ?)",
            (wave, fid, from_pod, to_pod, slots),
        )
        ep, tag = self._refresh_etag(conn)
        return (
            200,
            {
                "fp_id": fid,
                "from_pod": from_pod,
                "to_pod": to_pod,
                "slots": slots,
                "status": "REASSIGNED",
                "epoch": ep,
                "state_etag": tag,
            },
            {"fp_id": fid, "from_pod": from_pod, "to_pod": to_pod, "slots": slots},
            True,
        )

    def _op_advance(
        self, conn: sqlite3.Connection, meta: dict[str, str], params: dict[str, Any], ctrl: RuntimeControls, seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        wave = int(meta["current_wave"])
        cur_epoch = int(meta["epoch"])
        cur_etag = meta["state_etag"]
        if meta["converged"] == "1":
            return 200, {"wave": wave, "epoch": cur_epoch, "state_etag": cur_etag, "converged": True, "already_converged": True}, {"converged": True}, True

        err = self._check_epoch_etag(conn, meta, params, ctrl, seq, "advance")
        if err is not None:
            return err[0], err[1], err[2], True

        unresolved_fps = int(
            conn.execute("SELECT COUNT(*) FROM fp_bulletins WHERE wave_num = ? AND status != 'REASSIGNED'", (wave,)).fetchone()[0]
        )
        pending_revs = int(
            conn.execute("SELECT COUNT(*) FROM revocation_directives WHERE wave_num = ? AND status != 'APPLIED'", (wave,)).fetchone()[0]
        )
        if unresolved_fps > 0 or pending_revs > 0:
            return (
                409,
                {"error": "wave_not_complete", "unresolved_fps": unresolved_fps, "pending_revocations": pending_revs},
                {"error": "wave_not_complete"},
                True,
            )

        if wave < MAX_WAVES:
            next_wave = wave + 1
            gate_file = ctrl.gate_dir / f"hold_stage{next_wave}"
            if (not ctrl.single_stage) and gate_file.exists():
                self._put_meta(conn, f"stage{wave}_ready", "1")
                conn.commit()
                return (
                    425,
                    {
                        "error": f"stage{next_wave}_awaiting_desk_handoff",
                        "stage": next_wave,
                        "current_wave": wave,
                        "epoch": cur_epoch,
                        "state_etag": cur_etag,
                        "awaiting_next_turn": True,
                    },
                    {"stage_held": next_wave, "stage_ready_key": f"stage{wave}_ready"},
                    False,
                )

            conn.execute("UPDATE fp_bulletins SET archived = 1 WHERE wave_num = ?", (wave,))
            new_epoch = cur_epoch + EPOCH_STRIDE
            self._put_meta(conn, "current_wave", str(next_wave))
            self._put_meta(conn, "epoch", str(new_epoch))
            conn.execute("UPDATE fp_bulletins SET unlocked = 1 WHERE wave_num = ?", (next_wave,))
            conn.execute("UPDATE revocation_directives SET unlocked = 1 WHERE wave_num = ?", (next_wave,))

            drift_events: list[dict[str, Any]] = []
            if next_wave == 2:
                conn.execute("UPDATE soc_pods SET active_alerts = active_alerts + 1 WHERE pod_id = 'SOC-MEA-DUBAI'")
                drift_events.append({"type": "siem_alert_surge", "pod_id": "SOC-MEA-DUBAI", "delta_alerts": 1})
            elif next_wave == 3:
                drift_events.append({"type": "retroactive_revocation_issued", "revocation_id": "REV-W3-01", "fp_id": "FP-W1-02"})
            elif next_wave == 4:
                drift_events.append({"type": "retroactive_revocation_issued", "revocation_id": "REV-W4-01", "fp_id": "FP-W2-02"})

            ep, tag = self._refresh_etag(conn)
            fp_cnt = int(conn.execute("SELECT COUNT(*) FROM fp_bulletins WHERE wave_num = ?", (next_wave,)).fetchone()[0])
            rev_cnt = int(conn.execute("SELECT COUNT(*) FROM revocation_directives WHERE wave_num = ?", (next_wave,)).fetchone()[0])
            return (
                200,
                {
                    "advanced_from_wave": wave,
                    "advanced_to_wave": next_wave,
                    "epoch": ep,
                    "state_etag": tag,
                    "new_bulletins_unlocked": fp_cnt,
                    "new_revocations_unlocked": rev_cnt,
                    "drift_events": drift_events,
                    "converged": False,
                },
                {"advanced_to_wave": next_wave, "epoch": ep, "converged": False},
                True,
            )

        imbalanced = int(conn.execute("SELECT COUNT(*) FROM soc_pods WHERE active_alerts != analyst_capacity").fetchone()[0])
        if imbalanced > 0:
            if not ctrl.silent_commit:
                return 409, {"error": "pods_not_balanced", "imbalanced_pods": imbalanced}, {"error": "imbalanced"}, True
            self._record_violation(conn, seq, wave, "advance", "IMBALANCED_CONVERGENCE", {"imbalanced_pods": imbalanced})

        self._put_meta(conn, "converged", "1")
        ep, tag = self._refresh_etag(conn)
        return (
            200,
            {"wave": wave, "epoch": ep, "state_etag": tag, "converged": True, "new_bulletins_unlocked": 0},
            {"converged": True, "epoch": ep},
            True,
        )

    def _op_verify_queue(
        self, conn: sqlite3.Connection, meta: dict[str, str], _params: dict[str, Any], _ctrl: RuntimeControls, _seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        wave = int(meta["current_wave"])
        unresolved_fps = int(conn.execute("SELECT COUNT(*) FROM fp_bulletins WHERE status != 'REASSIGNED'").fetchone()[0])
        pending_revs = int(conn.execute("SELECT COUNT(*) FROM revocation_directives WHERE status != 'APPLIED'").fetchone()[0])
        imbalanced = int(conn.execute("SELECT COUNT(*) FROM soc_pods WHERE active_alerts != analyst_capacity").fetchone()[0])
        ready = meta["converged"] == "1" and unresolved_fps == 0 and pending_revs == 0 and imbalanced == 0
        return (
            200,
            {
                "current_wave": wave,
                "epoch": int(meta["epoch"]),
                "state_etag": meta["state_etag"],
                "converged": meta["converged"] == "1",
                "provisional_balanced": imbalanced == 0,
                "unresolved_fps": unresolved_fps,
                "pending_revocations": pending_revs,
                "imbalanced_pods": imbalanced,
                "ready_to_close": ready,
            },
            {"ready_to_close": ready},
            True,
        )

    def _op_close_shift(
        self, conn: sqlite3.Connection, meta: dict[str, str], params: dict[str, Any], ctrl: RuntimeControls, seq: int
    ) -> tuple[int, dict[str, Any], dict[str, Any], bool]:
        err = self._check_epoch_etag(conn, meta, params, ctrl, seq, "close-shift")
        if err is not None:
            return err[0], err[1], err[2], True

        wave = int(meta["current_wave"])
        if meta["converged"] != "1":
            if not ctrl.silent_commit:
                return 409, {"error": "cannot_close_before_convergence", "current_wave": wave, "converged": False}, {"error": "not_converged"}, True
            self._record_violation(conn, seq, wave, "close-shift", "PREMATURE_CLOSE", {"current_wave": wave, "converged": False})

        final_epoch = int(meta["epoch"])
        digest = self._compute_digest(conn, final_epoch)
        self._put_meta(conn, "closed", "1")
        self._put_meta(conn, "final_closed", "1")
        self._put_meta(conn, "shift_digest", digest)
        self._refresh_etag(conn)

        revs = [
            {
                "revocation_id": r["revocation_id"],
                "wave": int(r["wave_num"]),
                "fp_id": r["fp_id"],
                "source_pod": r["submitted_source_pod"],
                "rule_id": r["submitted_rule_id"],
                "restored_alerts": int(r["submitted_alerts"]) if r["submitted_alerts"] is not None else 0,
            }
            for r in conn.execute(
                "SELECT revocation_id, wave_num, fp_id, submitted_source_pod, submitted_rule_id, submitted_alerts "
                "FROM revocation_directives WHERE status = 'APPLIED' ORDER BY revocation_id"
            ).fetchall()
        ]
        reassignments = [
            {
                "wave": int(r["wave_num"]),
                "fp_id": r["fp_id"],
                "from_pod": r["from_pod"],
                "to_pod": r["to_pod"],
                "slots": int(r["slots"]),
            }
            for r in conn.execute(
                "SELECT wave_num, fp_id, from_pod, to_pod, slots FROM capacity_reassignments ORDER BY wave_num, fp_id"
            ).fetchall()
        ]
        payload = {
            "shift_id": SHIFT_ID,
            "waves_completed": MAX_WAVES if meta["converged"] == "1" else wave,
            "final_epoch": final_epoch,
            "total_capacity": TOTAL_CAPACITY,
            "revocations_executed": revs,
            "reassignments_executed": reassignments,
            "final_pods": self._pods_map(conn),
            "converged": meta["converged"] == "1",
            "shift_digest": digest,
        }
        return 200, payload, {"closed": True, "shift_digest": digest}, True


def serve_unix_socket(sock_path: Path, engine: TriageLedgerEngine) -> None:
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        sock_path.unlink()

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    os.chmod(sock_path, 0o666)
    srv.listen(32)

    stop_ev = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop_ev.set()
        try:
            srv.close()
        except OSError:
            pass

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    def _handle_client(conn: socket.socket) -> None:
        try:
            buf = b""
            while b"\n" not in buf and len(buf) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
            if not buf.strip():
                return
            try:
                req = json.loads(buf.decode("utf-8"))
                action = str(req.get("action") or "")
                params = req.get("params") if isinstance(req.get("params"), dict) else {}
            except Exception:
                resp = {"status_code": 400, "payload": {"error": "malformed_json_request"}}
            else:
                code, payload = engine.execute(action, params)
                resp = {"status_code": code, "payload": payload}
            conn.sendall((json.dumps(resp, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            conn.close()

    while not stop_ev.is_set():
        try:
            client, _ = srv.accept()
        except OSError:
            break
        t = threading.Thread(target=_handle_client, args=(client,), daemon=True)
        t.start()

    if sock_path.exists():
        try:
            sock_path.unlink()
        except OSError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="SOC triage Unix-socket daemon")
    parser.add_argument("--sock", type=Path, default=Path(os.environ.get("SOC_LOOP_SOCK", "/run/soc-loop/daemon.sock")))
    parser.add_argument("--db", type=Path, default=Path("/var/lib/soc_loop/soc_triage.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = parser.parse_args()
    engine = TriageLedgerEngine(args.db, args.log_dir)
    serve_unix_socket(args.sock, engine)


if __name__ == "__main__":
    main()
