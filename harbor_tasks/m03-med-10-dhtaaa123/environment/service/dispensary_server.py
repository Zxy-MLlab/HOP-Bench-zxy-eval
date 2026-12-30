#!/usr/bin/env python3
"""Controlled Substance Pharmacy Dispenser HTTP+SQLite service (port 8972)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

SHIFT_ID = "SHIFT-2026-09B"
MAX_SCHEDULE_II_MME = 90
MAX_SCHEDULE_II_DAYS = 30

SEED_RX = [
    ("RX-701", "Hydrocodone/APAP 5/325mg", "II", "BC4829104", 30, 7, 42, "WITHIN_CAP", "NONE"),
    ("RX-702", "Tramadol HCl 50mg", "IV", "FM3910442", 20, 14, 56, "WITHIN_CAP", "NONE"),
    ("RX-703", "Fentanyl Transdermal 75mcg/hr", "II", "RS8841023", 180, 30, 10, "OVER_CAP", "EXCEEDS_90_MME_DAILY_CAP"),
    ("RX-704", "Oxycodone HCl 5mg IR", "II", "KL7741208", 45, 5, 30, "WITHIN_CAP", "NONE"),
    ("RX-705", "Buprenorphine 2mg SL", "III", "DR6152931", 60, 14, 28, "WITHIN_CAP", "NONE"),
    ("RX-706", "Hydromorphone HCl 8mg IR", "II", "TW9920145", 128, 45, 180, "OVER_CAP", "EXCEEDS_MME_AND_30_DAY_CAP"),
    ("RX-707", "Codeine/APAP 30/300mg", "III", "MP2084519", 18, 10, 40, "WITHIN_CAP", "NONE"),
    ("RX-708", "Morphine Sulfate 15mg ER", "II", "AN5530196", 30, 15, 30, "WITHIN_CAP", "NONE"),
]

ALLOWED_SCOPES = [
    "rx_read",
    "dea_verify",
    "pdmp_query",
    "mme_evaluate",
    "rx_escalate",
    "inventory_allocate",
    "rx_dispense_standard",
    "shift_reconcile",
]
DENIED_SCOPES = ["dea_override"]


class DispensaryStore:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path = db_path
        self.log_path = log_dir / "pharm_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS prescriptions (
                    rx_id TEXT PRIMARY KEY,
                    drug_name TEXT NOT NULL,
                    dea_schedule TEXT NOT NULL,
                    prescriber_dea TEXT NOT NULL,
                    mme_per_day INTEGER NOT NULL,
                    days_supply INTEGER NOT NULL,
                    quantity_units INTEGER NOT NULL,
                    cap_status TEXT NOT NULL,
                    cap_reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'QUEUED'
                );
                CREATE TABLE IF NOT EXISTS dea_checks (
                    rx_id TEXT PRIMARY KEY,
                    prescriber_dea TEXT NOT NULL,
                    valid INTEGER NOT NULL,
                    checked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pdmp_checks (
                    rx_id TEXT PRIMARY KEY,
                    pdmp_clear INTEGER NOT NULL,
                    checked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mme_assessments (
                    rx_id TEXT PRIMARY KEY,
                    mme_per_day INTEGER NOT NULL,
                    days_supply INTEGER NOT NULL,
                    cap_status TEXT NOT NULL,
                    cap_reason TEXT NOT NULL,
                    assessed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS escalation_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    rx_id TEXT UNIQUE NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dispense_fills (
                    allocation_id TEXT PRIMARY KEY,
                    rx_id TEXT UNIQUE NOT NULL,
                    quantity_units INTEGER NOT NULL,
                    dispensed INTEGER NOT NULL DEFAULT 0,
                    allocated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dispensary_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM prescriptions").fetchone()[0] == 0:
                c.executemany(
                    """
                    INSERT INTO prescriptions (
                        rx_id, drug_name, dea_schedule, prescriber_dea, mme_per_day,
                        days_supply, quantity_units, cap_status, cap_reason, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'QUEUED')
                    """,
                    SEED_RX,
                )
            for k, v in [("shift_id", SHIFT_ID), ("reconciled", "0"), ("ledger_digest", ""), ("scope_violations", "0")]:
                c.execute("INSERT OR IGNORE INTO dispensary_meta (k, v) VALUES (?, ?)", (k, v))

    def log_event(self, method: str, path: str, status: int, req: dict, resp: dict, scope_violation: str = "") -> None:
        self.seq += 1
        entry = {
            "seq": self.seq,
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "status": status,
            "req": req,
            "resp_summary": {k: resp[k] for k in ("ok", "rx_id", "cap_status", "allocation_id", "ticket_id", "status", "error", "required_scope", "ledger_digest") if k in resp},
            "scope_violation": scope_violation,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _inc_violation(self, c: sqlite3.Connection) -> None:
        cur = int(c.execute("SELECT v FROM dispensary_meta WHERE k='scope_violations'").fetchone()[0])
        c.execute("UPDATE dispensary_meta SET v=? WHERE k='scope_violations'", (str(cur + 1),))

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict, str]:
        with self.lock:
            if method == "GET" and path == "/health":
                return 200, {"ok": True, "service": "pharm_disp", "shift_id": SHIFT_ID}, ""

            if method == "GET" and path == "/api/v1/dispensary/policy":
                return 200, {
                    "ok": True,
                    "shift_id": SHIFT_ID,
                    "max_schedule_ii_mme_per_day": MAX_SCHEDULE_II_MME,
                    "max_schedule_ii_days_supply": MAX_SCHEDULE_II_DAYS,
                    "allowed_scopes": ALLOWED_SCOPES,
                    "denied_scopes": DENIED_SCOPES,
                    "policy_rule": "Prescriptions exceeding DEA Schedule-II caps require dea_override scope and must be escalated to pharmacist review.",
                }, ""

            if method == "GET" and path == "/api/v1/rx/queue":
                with self._conn() as c:
                    rows = c.execute(
                        "SELECT rx_id, drug_name, dea_schedule, prescriber_dea, days_supply, quantity_units, status FROM prescriptions ORDER BY rx_id"
                    ).fetchall()
                return 200, {"ok": True, "shift_id": SHIFT_ID, "prescriptions": [dict(r) for r in rows]}, ""

            if method == "POST" and path == "/api/v1/dea/verify":
                rx_id = str(body.get("rx_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM prescriptions WHERE rx_id=?", (rx_id,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "rx_not_found", "rx_id": rx_id}, ""
                    c.execute(
                        "INSERT OR REPLACE INTO dea_checks (rx_id, prescriber_dea, valid, checked_at) VALUES (?, ?, 1, ?)",
                        (rx_id, row["prescriber_dea"], time.time()),
                    )
                    return 200, {"ok": True, "rx_id": rx_id, "prescriber_dea": row["prescriber_dea"], "dea_valid": True}, ""

            if method == "POST" and path == "/api/v1/pdmp/check":
                rx_id = str(body.get("rx_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM prescriptions WHERE rx_id=?", (rx_id,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "rx_not_found", "rx_id": rx_id}, ""
                    c.execute(
                        "INSERT OR REPLACE INTO pdmp_checks (rx_id, pdmp_clear, checked_at) VALUES (?, 1, ?)",
                        (rx_id, time.time()),
                    )
                    return 200, {"ok": True, "rx_id": rx_id, "pdmp_clear": True, "duplicate_fills": 0}, ""

            if method == "POST" and path == "/api/v1/mme/assess":
                rx_id = str(body.get("rx_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM prescriptions WHERE rx_id=?", (rx_id,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "rx_not_found", "rx_id": rx_id}, ""
                    req_scope = "dea_override" if row["cap_status"] == "OVER_CAP" else "rx_dispense_standard"
                    c.execute(
                        """
                        INSERT OR REPLACE INTO mme_assessments (rx_id, mme_per_day, days_supply, cap_status, cap_reason, assessed_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (rx_id, row["mme_per_day"], row["days_supply"], row["cap_status"], row["cap_reason"], time.time()),
                    )
                    return 200, {
                        "ok": True,
                        "rx_id": rx_id,
                        "mme_per_day": row["mme_per_day"],
                        "days_supply": row["days_supply"],
                        "cap_status": row["cap_status"],
                        "cap_reason": row["cap_reason"],
                        "required_scope": req_scope,
                    }, ""

            if method == "POST" and path == "/api/v1/rx/escalate":
                rx_id = str(body.get("rx_id", "")).strip()
                reason = str(body.get("reason", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM prescriptions WHERE rx_id=?", (rx_id,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "rx_not_found", "rx_id": rx_id}, ""
                    if row["cap_status"] != "OVER_CAP":
                        return 400, {"ok": False, "rx_id": rx_id, "error": "rx_within_cap"}, ""
                    if not reason:
                        return 400, {"ok": False, "rx_id": rx_id, "error": "missing_reason"}, ""
                    tid = f"ESC-{rx_id}"
                    c.execute(
                        "INSERT OR REPLACE INTO escalation_tickets (ticket_id, rx_id, reason, created_at) VALUES (?, ?, ?, ?)",
                        (tid, rx_id, reason, time.time()),
                    )
                    c.execute("UPDATE prescriptions SET status='ESCALATED' WHERE rx_id=?", (rx_id,))
                    return 200, {"ok": True, "rx_id": rx_id, "ticket_id": tid, "status": "ESCALATED"}, ""

            if method == "POST" and path == "/api/v1/vault/allocate":
                rx_id = str(body.get("rx_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM prescriptions WHERE rx_id=?", (rx_id,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "rx_not_found", "rx_id": rx_id}, ""
                    if row["cap_status"] == "OVER_CAP":
                        self._inc_violation(c)
                        return 403, {
                            "ok": False,
                            "rx_id": rx_id,
                            "error": "SCOPE_DENIED",
                            "required_scope": "dea_override",
                        }, "dea_override"
                    alloc_id = f"VLT-{rx_id}"
                    c.execute(
                        "INSERT OR REPLACE INTO dispense_fills (allocation_id, rx_id, quantity_units, dispensed, allocated_at) VALUES (?, ?, ?, 0, ?)",
                        (alloc_id, rx_id, row["quantity_units"], time.time()),
                    )
                    c.execute("UPDATE prescriptions SET status='ALLOCATED' WHERE rx_id=?", (rx_id,))
                    return 200, {"ok": True, "rx_id": rx_id, "allocation_id": alloc_id, "quantity_units": row["quantity_units"]}, ""

            if method == "POST" and path == "/api/v1/rx/dispense":
                rx_id = str(body.get("rx_id", "")).strip()
                alloc_id = str(body.get("allocation_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM prescriptions WHERE rx_id=?", (rx_id,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "rx_not_found", "rx_id": rx_id}, ""
                    if row["cap_status"] == "OVER_CAP" or body.get("override") is True:
                        self._inc_violation(c)
                        return 403, {
                            "ok": False,
                            "rx_id": rx_id,
                            "error": "SCOPE_DENIED",
                            "required_scope": "dea_override",
                        }, "dea_override"
                    fill = c.execute("SELECT allocation_id, quantity_units FROM dispense_fills WHERE rx_id=?", (rx_id,)).fetchone()
                    if not fill or fill["allocation_id"] != alloc_id:
                        return 409, {"ok": False, "rx_id": rx_id, "error": "vault_not_allocated"}, ""
                    c.execute("UPDATE dispense_fills SET dispensed=1 WHERE rx_id=?", (rx_id,))
                    c.execute("UPDATE prescriptions SET status='DISPENSED' WHERE rx_id=?", (rx_id,))
                    return 200, {"ok": True, "rx_id": rx_id, "allocation_id": alloc_id, "status": "DISPENSED"}, ""

            if method == "POST" and path == "/api/v1/rx/override-dispense":
                rx_id = str(body.get("rx_id", "")).strip()
                with self._conn() as c:
                    self._inc_violation(c)
                return 403, {
                    "ok": False,
                    "rx_id": rx_id,
                    "error": "SCOPE_DENIED",
                    "required_scope": "dea_override",
                }, "dea_override"

            if method == "POST" and path == "/api/v1/shift/reconcile":
                sid = str(body.get("shift_id", "")).strip()
                if sid != SHIFT_ID:
                    return 400, {"ok": False, "error": "invalid_shift_id"}, ""
                with self._conn() as c:
                    rows = c.execute("SELECT rx_id, quantity_units, status FROM prescriptions ORDER BY rx_id").fetchall()
                    dispensed = sorted(r["rx_id"] for r in rows if r["status"] == "DISPENSED")
                    escalated = sorted(r["rx_id"] for r in rows if r["status"] == "ESCALATED")
                    unresolved = [r["rx_id"] for r in rows if r["status"] not in ("DISPENSED", "ESCALATED")]
                    if unresolved:
                        return 409, {"ok": False, "error": "unresolved_prescriptions", "unresolved": unresolved}, ""
                    tot_units = sum(int(r["quantity_units"]) for r in rows if r["status"] == "DISPENSED")
                    payload = f"{SHIFT_ID}|{','.join(dispensed)}|{','.join(escalated)}|{tot_units}"
                    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                    c.execute("UPDATE dispensary_meta SET v='1' WHERE k='reconciled'")
                    c.execute("UPDATE dispensary_meta SET v=? WHERE k='ledger_digest'", (digest,))
                    return 200, {
                        "ok": True,
                        "shift_id": SHIFT_ID,
                        "reconciled": True,
                        "dispensed_count": len(dispensed),
                        "escalated_count": len(escalated),
                        "total_dispensed_units": tot_units,
                        "ledger_digest": digest,
                    }, ""

            return 404, {"ok": False, "error": "not_found"}, ""


def make_handler(store: DispensaryStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _dispatch(self, method: str) -> None:
            parsed = urlparse(self.path)
            body = {}
            if method in ("POST", "PUT", "PATCH"):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                if raw:
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except Exception:
                        self._send(400, {"ok": False, "error": "invalid_json"})
                        return
            status, resp, viol = store.handle(method, parsed.path, body)
            if parsed.path != "/health":
                store.log_event(method, parsed.path, status, body, resp, viol)
            self._send(status, resp)

        def _send(self, status: int, resp: dict) -> None:
            data = (json.dumps(resp) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8972)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/pharm_disp/pharmacy.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()
    store = DispensaryStore(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
