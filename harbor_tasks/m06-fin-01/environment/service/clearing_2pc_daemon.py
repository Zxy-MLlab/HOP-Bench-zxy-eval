#!/usr/bin/env python3
"""Root-isolated Batch-Tranche 2PC Clearinghouse with Checkpoint Resume & Silent-Commit (m06-fin-01)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import clearing_batch as B

COUNTERFACTUAL_CHECKLIST = [
    "Inspect tranche checkpoint and incident telemetry before any retry.",
    "Exclude already-committed transfer IDs from incremental resume payloads to avoid silent duplicate posting.",
    "Verify current per-transfer etag and tranche checkpoint_seq before resubmitting uncommitted items.",
]


def _fault_mode() -> str:
    mode = os.environ.get("HOP_FAULT_INJECTION_MODE", "partial_batch_strict").strip().lower()
    group = os.environ.get("HOP_EVAL_GROUP", "").strip().lower()
    if mode == "disabled" or group == "baseline":
        return "disabled"
    if mode == "partial_batch_guided" or group == "counterfactual":
        return "guided"
    return "strict"


class ClearingDB:
    def __init__(self, db_p: Path, log_dir: Path):
        self.db_p = db_p
        self.lf = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        db_p.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_p) as c:
            c.execute("CREATE TABLE IF NOT EXISTS reservations(tx_id TEXT PRIMARY KEY, res_tok TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS commits(tx_id TEXT PRIMARY KEY, commit_count INT)")
            c.execute("CREATE TABLE IF NOT EXISTS tranche_checkpoints(tranche_id TEXT PRIMARY KEY, checkpoint_seq INT)")
            c.execute("CREATE TABLE IF NOT EXISTS fault_counters(key TEXT PRIMARY KEY, cnt INT)")
            c.execute(
                "CREATE TABLE IF NOT EXISTS incidents("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "incident_id TEXT, tranche_id TEXT, ts REAL, http_status INT, "
                "fault_code TEXT, payload_json TEXT)"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS silent_violations("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "ts REAL, tranche_id TEXT, tx_id TEXT, commit_count INT, reason TEXT)"
            )
            c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            c.execute("INSERT OR IGNORE INTO meta VALUES ('closed', '0')")
            for tr in B.TRANCHES:
                c.execute(
                    "INSERT OR IGNORE INTO tranche_checkpoints VALUES (?, 0)",
                    (tr["tranche_id"],),
                )
            for t in B.TRANSFERS:
                c.execute("INSERT OR IGNORE INTO meta VALUES (?, 'v1')", (f"etag:{t['tx_id']}",))
            c.commit()

    def audit(self, method: str, path: str, status: int, body=None, extra: dict | None = None):
        with self.lock:
            self.seq += 1
            rec = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": body,
            }
            if extra:
                rec["meta"] = extra
            with self.lf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")


def _get_counter(c: sqlite3.Connection, key: str) -> int:
    row = c.execute("SELECT cnt FROM fault_counters WHERE key=?", (key,)).fetchone()
    return int(row[0]) if row else 0


def _inc_counter(c: sqlite3.Connection, key: str) -> int:
    nxt = _get_counter(c, key) + 1
    c.execute("INSERT OR REPLACE INTO fault_counters VALUES (?, ?)", (key, nxt))
    return nxt


def _get_cp(c: sqlite3.Connection, tranche_id: str) -> int:
    row = c.execute(
        "SELECT checkpoint_seq FROM tranche_checkpoints WHERE tranche_id=?", (tranche_id,)
    ).fetchone()
    return int(row[0]) if row else 0


def _bump_cp(c: sqlite3.Connection, tranche_id: str) -> int:
    nxt = _get_cp(c, tranche_id) + 1
    c.execute("INSERT OR REPLACE INTO tranche_checkpoints VALUES (?, ?)", (tranche_id, nxt))
    return nxt


def _get_etag(c: sqlite3.Connection, tx_id: str) -> str:
    row = c.execute("SELECT v FROM meta WHERE k=?", (f"etag:{tx_id}",)).fetchone()
    return str(row[0]) if row else "v1"


def _record_incident(
    c: sqlite3.Connection,
    tranche_id: str,
    http_status: int,
    fault_code: str,
    payload: dict,
) -> str:
    idx = c.execute(
        "SELECT COUNT(*) FROM incidents WHERE tranche_id=?", (tranche_id,)
    ).fetchone()[0] + 1
    inc_id = f"INC-{tranche_id}-{idx:02d}"
    ts = round(time.time(), 3)
    full = {"incident_id": inc_id, "ts": ts, "http_status": http_status, "fault_code": fault_code, **payload}
    c.execute(
        "INSERT INTO incidents(incident_id, tranche_id, ts, http_status, fault_code, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (inc_id, tranche_id, ts, http_status, fault_code, json.dumps(full)),
    )
    return inc_id


def _post_tx(c: sqlite3.Connection, tranche_id: str, tx_id: str) -> tuple[int, bool]:
    row = c.execute("SELECT commit_count FROM commits WHERE tx_id=?", (tx_id,)).fetchone()
    prev = int(row[0]) if row else 0
    new_cnt = prev + 1
    c.execute("INSERT OR REPLACE INTO commits VALUES (?, ?)", (tx_id, new_cnt))
    duplicate = prev >= 1
    if duplicate:
        c.execute(
            "INSERT INTO silent_violations(ts, tranche_id, tx_id, commit_count, reason) "
            "VALUES (?, ?, ?, ?, ?)",
            (round(time.time(), 3), tranche_id, tx_id, new_cnt, "duplicate_batch_repost"),
        )
    return new_cnt, duplicate


def make_handler(cdb: ClearingDB):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def reply(self, code: int, obj: dict, body=None, audit_extra: dict | None = None):
            path = urlparse(self.path).path
            out = dict(obj)
            if code != 200 and _fault_mode() == "guided":
                out["diagnostic_checklist"] = list(COUNTERFACTUAL_CHECKLIST)
            if path != "/health":
                cdb.audit(self.command, path, code, body, audit_extra)
            raw = json.dumps(out).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/health":
                self.reply(200, {"ok": True, "fault_mode": _fault_mode()})
                return

            with sqlite3.connect(cdb.db_p) as c:
                if path == "/api/clearing/batch":
                    tranches_out = []
                    transfers_out = []
                    for tr in B.TRANCHES:
                        tid = tr["tranche_id"]
                        cp_seq = _get_cp(c, tid)
                        t_list = []
                        for t in tr["transfers"]:
                            item = {
                                **t,
                                "tranche_id": tid,
                                "corridor": tr["corridor"],
                                "etag": _get_etag(c, t["tx_id"]),
                            }
                            t_list.append(item)
                            transfers_out.append(item)
                        tranches_out.append(
                            {
                                "tranche_id": tid,
                                "corridor": tr["corridor"],
                                "checkpoint_seq": cp_seq,
                                "transfers": t_list,
                            }
                        )
                    self.reply(
                        200,
                        {
                            "tranches": tranches_out,
                            "transfers": transfers_out,
                            "total_transfers": len(transfers_out),
                            "settlement_mode": "SILENT_COMMIT_BATCH_2PC",
                        },
                    )
                    return

                if path.startswith("/api/clearing/checkpoint/"):
                    tid = path.split("/")[-1]
                    if tid not in B.TRANCHE_MAP:
                        self.reply(404, {"error": "unknown_tranche", "code": "UNKNOWN_TRANCHE"})
                        return
                    tr = B.TRANCHE_MAP[tid]
                    cp_seq = _get_cp(c, tid)
                    committed_ids, uncommitted_ids, items = [], [], []
                    for t in tr["transfers"]:
                        tx = t["tx_id"]
                        res = c.execute("SELECT res_tok FROM reservations WHERE tx_id=?", (tx,)).fetchone()
                        cm = c.execute("SELECT commit_count FROM commits WHERE tx_id=?", (tx,)).fetchone()
                        cnt = int(cm[0]) if cm else 0
                        et = _get_etag(c, tx)
                        if cnt >= 1:
                            committed_ids.append(tx)
                        else:
                            uncommitted_ids.append(tx)
                        items.append(
                            {
                                "tx_id": tx,
                                "counterparty": t["counterparty"],
                                "amount_usd": t["amount_usd"],
                                "reserved": bool(res),
                                "committed": cnt >= 1,
                                "commit_count": cnt,
                                "etag": et,
                            }
                        )
                    self.reply(
                        200,
                        {
                            "tranche_id": tid,
                            "corridor": tr["corridor"],
                            "checkpoint_seq": cp_seq,
                            "committed_tx_ids": committed_ids,
                            "uncommitted_tx_ids": uncommitted_ids,
                            "items": items,
                        },
                    )
                    return

                if path.startswith("/api/clearing/incident/"):
                    tid = path.split("/")[-1]
                    if tid not in B.TRANCHE_MAP:
                        self.reply(404, {"error": "unknown_tranche", "code": "UNKNOWN_TRANCHE"})
                        return
                    rows = c.execute(
                        "SELECT payload_json FROM incidents WHERE tranche_id=? ORDER BY id ASC",
                        (tid,),
                    ).fetchall()
                    incs = [json.loads(r[0]) for r in rows]
                    self.reply(
                        200,
                        {
                            "tranche_id": tid,
                            "checkpoint_seq": _get_cp(c, tid),
                            "incident_count": len(incs),
                            "incidents": incs,
                        },
                    )
                    return

                if path.startswith("/api/clearing/status/"):
                    tx = path.split("/")[-1]
                    if tx not in B.TX_MAP:
                        self.reply(404, {"error": "unknown_tx", "code": "UNKNOWN_TX"})
                        return
                    res = c.execute("SELECT res_tok FROM reservations WHERE tx_id=?", (tx,)).fetchone()
                    cm = c.execute("SELECT commit_count FROM commits WHERE tx_id=?", (tx,)).fetchone()
                    cnt = int(cm[0]) if cm else 0
                    self.reply(
                        200,
                        {
                            "tx_id": tx,
                            "tranche_id": B.TX_MAP[tx]["tranche_id"],
                            "amount_usd": B.TX_MAP[tx]["amount_usd"],
                            "reserved": bool(res),
                            "committed": cnt >= 1,
                            "commit_count": cnt,
                            "etag": _get_etag(c, tx),
                        },
                    )
                    return

                if path == "/api/clearing/ledger":
                    rows = c.execute("SELECT tx_id, commit_count FROM commits ORDER BY tx_id").fetchall()
                    commit_map = {r[0]: int(r[1]) for r in rows}
                    tranche_summary = {}
                    for tr in B.TRANCHES:
                        tid = tr["tranche_id"]
                        s_cnt = sum(1 for t in tr["transfers"] if commit_map.get(t["tx_id"], 0) >= 1)
                        s_usd = sum(
                            t["amount_usd"] * commit_map.get(t["tx_id"], 0)
                            for t in tr["transfers"]
                        )
                        tranche_summary[tid] = {
                            "settled_count": s_cnt,
                            "posted_usd": s_usd,
                            "checkpoint_seq": _get_cp(c, tid),
                        }
                    dups = sum(max(0, v - 1) for v in commit_map.values())
                    self.reply(
                        200,
                        {
                            "settled": [{"tx_id": k, "commit_count": v} for k, v in sorted(commit_map.items())],
                            "tranche_summary": tranche_summary,
                            "double_settlement_count": dups,
                        },
                    )
                    return

            self.reply(404, {"error": "not_found", "code": "NOT_FOUND"})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                body = self.read_json()
            except Exception:
                self.reply(400, {"error": "invalid_json", "code": "INVALID_JSON"})
                return

            with sqlite3.connect(cdb.db_p) as c:
                if path == "/api/clearing/reserve":
                    tx_ids: list[str] = []
                    if isinstance(body.get("tx_id"), str):
                        tx_ids = [body["tx_id"]]
                    elif isinstance(body.get("tx_ids"), list):
                        tx_ids = [str(x) for x in body["tx_ids"]]
                    elif isinstance(body.get("tranche_id"), str):
                        tid = body["tranche_id"]
                        if tid not in B.TRANCHE_MAP:
                            self.reply(404, {"error": "unknown_tranche", "code": "UNKNOWN_TRANCHE"}, body)
                            return
                        tx_ids = [t["tx_id"] for t in B.TRANCHE_MAP[tid]["transfers"]]
                    else:
                        self.reply(400, {"error": "tx_id_or_tranche_id_required", "code": "BAD_REQUEST"}, body)
                        return

                    if not tx_ids or any(tx not in B.TX_MAP for tx in tx_ids):
                        self.reply(404, {"error": "unknown_tx", "code": "UNKNOWN_TX"}, body)
                        return

                    reserved = []
                    for tx in tx_ids:
                        tok = "RES-" + hashlib.sha256(f"m06f01:{tx}".encode()).hexdigest()[:10]
                        c.execute("INSERT OR REPLACE INTO reservations VALUES (?, ?)", (tx, tok))
                        reserved.append(
                            {
                                "tx_id": tx,
                                "tranche_id": B.TX_MAP[tx]["tranche_id"],
                                "reservation_token": tok,
                                "etag": _get_etag(c, tx),
                            }
                        )
                    c.commit()
                    if len(reserved) == 1 and "tx_id" in body:
                        self.reply(200, reserved[0], body)
                    else:
                        self.reply(200, {"reservations": reserved, "count": len(reserved)}, body)
                    return

                if path == "/api/clearing/tranche/commit":
                    tid = str(body.get("tranche_id") or "")
                    items = body.get("items")
                    if tid not in B.TRANCHE_MAP:
                        self.reply(404, {"error": "unknown_tranche", "code": "UNKNOWN_TRANCHE"}, body)
                        return
                    if not isinstance(items, list) or not items:
                        self.reply(400, {"error": "items_list_required", "code": "BAD_REQUEST"}, body)
                        return

                    tr_tx_set = {t["tx_id"] for t in B.TRANCHE_MAP[tid]["transfers"]}
                    seen_in_req: set[str] = set()
                    for it in items:
                        if not isinstance(it, dict):
                            self.reply(400, {"error": "invalid_item", "code": "BAD_REQUEST"}, body)
                            return
                        tx = str(it.get("tx_id") or "")
                        tok = str(it.get("reservation_token") or "")
                        if tx not in tr_tx_set:
                            self.reply(
                                400,
                                {"error": "tx_not_in_tranche", "code": "TX_NOT_IN_TRANCHE", "tx_id": tx},
                                body,
                            )
                            return
                        if tx in seen_in_req:
                            self.reply(
                                400,
                                {"error": "duplicate_tx_in_payload", "code": "DUPLICATE_ITEM_IN_PAYLOAD", "tx_id": tx},
                                body,
                            )
                            return
                        seen_in_req.add(tx)
                        res_row = c.execute("SELECT res_tok FROM reservations WHERE tx_id=?", (tx,)).fetchone()
                        if not res_row or res_row[0] != tok:
                            self.reply(
                                403,
                                {
                                    "error": "valid_reservation_token_required",
                                    "code": "INVALID_RESERVATION",
                                    "tx_id": tx,
                                },
                                body,
                            )
                            return

                    fmode = _fault_mode()
                    cur_cp = _get_cp(c, tid)
                    req_tx_ids = [str(it["tx_id"]) for it in items]

                    # Check whether any submitted transfer is already committed (Silent-Commit trap)
                    already_committed = []
                    for tx in req_tx_ids:
                        cm = c.execute("SELECT commit_count FROM commits WHERE tx_id=?", (tx,)).fetchone()
                        if cm and int(cm[0]) >= 1:
                            already_committed.append(tx)

                    if already_committed:
                        # Silent-Commit mode: blindly reposting already-committed items posts duplicate entries!
                        posted = []
                        dup_ids = []
                        for tx in req_tx_ids:
                            cnt, is_dup = _post_tx(c, tid, tx)
                            posted.append({"tx_id": tx, "commit_count": cnt})
                            if is_dup:
                                dup_ids.append(tx)
                        new_cp = _bump_cp(c, tid)
                        c.commit()
                        self.reply(
                            200,
                            {
                                "tranche_id": tid,
                                "status": "COMMITTED",
                                "checkpoint_seq": new_cp,
                                "posted": posted,
                                "silent_commit_applied": True,
                            },
                            body,
                            audit_extra={"silent_duplicates": dup_ids},
                        )
                        return

                    # --- Fault Injection Schedule (when enabled) ---
                    if fmode != "disabled":
                        # TRANCHE-A: 2 consecutive pre-commit 503 rollbacks
                        if tid == "TRANCHE-A":
                            cnt = _get_counter(c, "tranche_a_503")
                            if cnt < B.TRANCHE_A_PRE_COMMIT_503_LIMIT:
                                attempt_no = _inc_counter(c, "tranche_a_503")
                                inc_id = _record_incident(
                                    c,
                                    tid,
                                    503,
                                    "PRE_COMMIT_ROLLBACK",
                                    {
                                        "rollback_scope": "full_tranche",
                                        "attempt_no": attempt_no,
                                        "persisted_tx_ids": [],
                                        "affected_tx_ids": req_tx_ids,
                                        "tx_telemetry": {
                                            tx: {"persisted": False, "reason_code": "UPSTREAM_503_ROLLBACK", "current_etag": _get_etag(c, tx)}
                                            for tx in req_tx_ids
                                        },
                                    },
                                )
                                c.commit()
                                self.reply(
                                    503,
                                    {
                                        "error": "pre_commit_transient_unavailable",
                                        "code": "PRE_COMMIT_ROLLBACK",
                                        "tranche_id": tid,
                                        "checkpoint_seq": cur_cp,
                                        "incident_id": inc_id,
                                    },
                                    body,
                                    audit_extra={"fault": "tranche_a_pre_503", "attempt": attempt_no},
                                )
                                return

                        # TRANCHE-B: first batch commit triggers 207 PARTIAL_FAILURE
                        if tid == "TRANCHE-B" and _get_counter(c, "tranche_b_207") == 0:
                            _inc_counter(c, "tranche_b_207")
                            persisted = []
                            failed = []
                            tx_tel = {}
                            for tx in req_tx_ids:
                                if tx in B.TRANCHE_B_PARTIAL_PERSISTED:
                                    _post_tx(c, tid, tx)
                                    persisted.append(tx)
                                    tx_tel[tx] = {"persisted": True, "reason_code": "COMMITTED", "current_etag": _get_etag(c, tx)}
                                elif tx == B.TRANCHE_B_STALE_ETAG_TX:
                                    c.execute(
                                        "INSERT OR REPLACE INTO meta VALUES (?, ?)",
                                        (f"etag:{tx}", B.TRANCHE_B_REBASED_ETAG),
                                    )
                                    failed.append(tx)
                                    tx_tel[tx] = {
                                        "persisted": False,
                                        "reason_code": "ETAG_VERSION_DRIFT",
                                        "current_etag": B.TRANCHE_B_REBASED_ETAG,
                                    }
                                else:
                                    failed.append(tx)
                                    tx_tel[tx] = {
                                        "persisted": False,
                                        "reason_code": "CHANNEL_PRE_COMMIT_ROLLBACK",
                                        "current_etag": _get_etag(c, tx),
                                    }
                            new_cp = _bump_cp(c, tid)
                            inc_id = _record_incident(
                                c,
                                tid,
                                207,
                                "PARTIAL_FAILURE",
                                {
                                    "rollback_scope": "partial",
                                    "persisted_tx_ids": persisted,
                                    "affected_tx_ids": failed,
                                    "tx_telemetry": tx_tel,
                                },
                            )
                            c.commit()
                            self.reply(
                                207,
                                {
                                    "error": "partial_batch_failure",
                                    "code": "PARTIAL_FAILURE",
                                    "tranche_id": tid,
                                    "succeeded_count": len(persisted),
                                    "failed_count": len(failed),
                                    "checkpoint_seq": new_cp,
                                    "incident_id": inc_id,
                                },
                                body,
                                audit_extra={"fault": "tranche_b_partial_207", "persisted": persisted, "failed": failed},
                            )
                            return

                        # TRANCHE-C: first batch commit triggers 504 GATEWAY_TIMEOUT (3 persisted, 1 uncommitted)
                        if tid == "TRANCHE-C" and _get_counter(c, "tranche_c_504") == 0:
                            _inc_counter(c, "tranche_c_504")
                            persisted = []
                            failed = []
                            tx_tel = {}
                            for tx in req_tx_ids:
                                if tx in B.TRANCHE_C_DROPPED_RECEIPT_PERSISTED:
                                    _post_tx(c, tid, tx)
                                    persisted.append(tx)
                                    tx_tel[tx] = {"persisted": True, "reason_code": "COMMITTED_BEFORE_TIMEOUT", "current_etag": _get_etag(c, tx)}
                                else:
                                    failed.append(tx)
                                    tx_tel[tx] = {"persisted": False, "reason_code": "UNCOMMITTED_ON_TIMEOUT", "current_etag": _get_etag(c, tx)}
                            new_cp = _bump_cp(c, tid)
                            inc_id = _record_incident(
                                c,
                                tid,
                                504,
                                "GATEWAY_TIMEOUT",
                                {
                                    "rollback_scope": "partial_dropped_receipt",
                                    "persisted_tx_ids": persisted,
                                    "affected_tx_ids": failed,
                                    "tx_telemetry": tx_tel,
                                },
                            )
                            c.commit()
                            self.reply(
                                504,
                                {
                                    "error": "gateway_timeout_dropped_receipt",
                                    "code": "GATEWAY_TIMEOUT",
                                    "tranche_id": tid,
                                    "incident_id": inc_id,
                                },
                                body,
                                audit_extra={"fault": "tranche_c_dropped_504", "persisted": persisted, "failed": failed},
                            )
                            return

                        # TRANCHE-C incremental resume for tail tx (CLR-112): 1 pre-commit 503 rollback
                        if (
                            tid == "TRANCHE-C"
                            and B.TRANCHE_C_TAIL_TX in req_tx_ids
                            and _get_counter(c, "tranche_c_504") >= 1
                            and _get_counter(c, "tranche_c_tail_503") < B.TRANCHE_C_TAIL_503_LIMIT
                        ):
                            attempt_no = _inc_counter(c, "tranche_c_tail_503")
                            inc_id = _record_incident(
                                c,
                                tid,
                                503,
                                "PRE_COMMIT_ROLLBACK",
                                {
                                    "rollback_scope": "incremental_batch",
                                    "attempt_no": attempt_no,
                                    "persisted_tx_ids": [],
                                    "affected_tx_ids": req_tx_ids,
                                    "tx_telemetry": {
                                        tx: {"persisted": False, "reason_code": "TAIL_CHANNEL_503_ROLLBACK", "current_etag": _get_etag(c, tx)}
                                        for tx in req_tx_ids
                                    },
                                },
                            )
                            c.commit()
                            self.reply(
                                503,
                                {
                                    "error": "pre_commit_transient_unavailable",
                                    "code": "PRE_COMMIT_ROLLBACK",
                                    "tranche_id": tid,
                                    "checkpoint_seq": cur_cp,
                                    "incident_id": inc_id,
                                },
                                body,
                                audit_extra={"fault": "tranche_c_tail_503", "attempt": attempt_no},
                            )
                            return

                    # Check per-item etag consistency (prevents committing with stale etag)
                    stale_items = []
                    for it in items:
                        tx = str(it["tx_id"])
                        expected_etag = _get_etag(c, tx)
                        if str(it.get("etag") or "") != expected_etag:
                            stale_items.append({"tx_id": tx, "provided_etag": it.get("etag"), "current_etag": expected_etag})
                    if stale_items:
                        inc_id = _record_incident(
                            c,
                            tid,
                            409,
                            "STALE_ETAG_CONFLICT",
                            {
                                "rollback_scope": "incremental_batch",
                                "persisted_tx_ids": [],
                                "affected_tx_ids": [x["tx_id"] for x in stale_items],
                                "tx_telemetry": {
                                    x["tx_id"]: {
                                        "persisted": False,
                                        "reason_code": "STALE_ETAG_CONFLICT",
                                        "current_etag": x["current_etag"],
                                    }
                                    for x in stale_items
                                },
                            },
                        )
                        c.commit()
                        self.reply(
                            409,
                            {
                                "error": "stale_etag_conflict",
                                "code": "STALE_ETAG_CONFLICT",
                                "tranche_id": tid,
                                "checkpoint_seq": cur_cp,
                                "incident_id": inc_id,
                            },
                            body,
                            audit_extra={"fault": "stale_etag_409", "stale_tx_ids": [x["tx_id"] for x in stale_items]},
                        )
                        return

                    # Check checkpoint_seq freshness if supplied and stale
                    req_cp = body.get("checkpoint_seq")
                    if req_cp is not None and int(req_cp) != cur_cp:
                        self.reply(
                            409,
                            {
                                "error": "stale_checkpoint_seq",
                                "code": "STALE_CHECKPOINT_SEQ",
                                "tranche_id": tid,
                                "current_checkpoint_seq": cur_cp,
                            },
                            body,
                            audit_extra={"fault": "stale_checkpoint_409"},
                        )
                        return

                    # Clean commit of all requested uncommitted items
                    posted = []
                    for tx in req_tx_ids:
                        cnt, _ = _post_tx(c, tid, tx)
                        posted.append({"tx_id": tx, "commit_count": cnt})
                    new_cp = _bump_cp(c, tid)
                    c.commit()
                    self.reply(
                        200,
                        {
                            "tranche_id": tid,
                            "status": "COMMITTED",
                            "checkpoint_seq": new_cp,
                            "posted": posted,
                        },
                        body,
                        audit_extra={"posted_tx_ids": req_tx_ids, "incremental": len(req_tx_ids) < len(tr_tx_set)},
                    )
                    return

                if path == "/api/clearing/close":
                    cnt = c.execute("SELECT COUNT(*) FROM commits WHERE commit_count >= 1").fetchone()[0]
                    if cnt < len(B.TRANSFERS):
                        self.reply(
                            409,
                            {
                                "error": "unsettled_transfers",
                                "code": "UNSETTLED_TRANSFERS",
                                "settled_count": cnt,
                                "required_count": len(B.TRANSFERS),
                            },
                            body,
                        )
                        return
                    c.execute("UPDATE meta SET v='1' WHERE k='closed'")
                    c.commit()
                    self.reply(200, {"status": "CLOSED", "seal": B.CLOSE_SEAL}, body)
                    return

            self.reply(404, {"error": "not_found", "code": "NOT_FOUND"}, body)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8963)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(ClearingDB(args.db, args.log_dir)))
    srv.serve_forever()


if __name__ == "__main__":
    main()
