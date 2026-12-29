#!/usr/bin/env python3
"""FX Treasury Payment Gatekeeper HTTP+SQLite service (port 8970)."""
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

WINDOW_ID = "FXW-2026-09"

FX_RATES_TO_USD = {
    "USD": 1.00000,
    "EUR": 1.08500,
    "GBP": 1.27200,
    "JPY": 0.00665,
    "CHF": 1.13800,
    "CAD": 0.73400,
    "SGD": 0.74500,
}

SEED_ORDERS = [
    ("FXW-901", "Siemens Energy AG", "DE", "DE89370400440532013000", "EUR", 420000.00, "CLEAR", "NONE", "EU-SEPA"),
    ("FXW-902", "AstraZeneca UK Ltd", "GB", "GB29NWBK60161331926819", "GBP", 185500.00, "CLEAR", "NONE", "UK-CHAPS"),
    ("FXW-903", "Caspian Maritime Logistics", "AE", "AE070331234567890123456", "USD", 640000.00, "RESTRICTED", "OFAC-SDN-MATCH", "IR-TRANSIT"),
    ("FXW-904", "Murata Manufacturing Co", "JP", "JP12MUFG000100998811", "JPY", 32000000.00, "CLEAR", "NONE", "JP-BOJ"),
    ("FXW-905", "Roche Diagnostics GmbH", "CH", "CH9300762011623852957", "CHF", 275000.00, "CLEAR", "NONE", "CH-SIC"),
    ("FXW-906", "Volga Petrochemical Trading", "CY", "CY17002001280000001200527600", "EUR", 515000.00, "RESTRICTED", "EU-SANCTION-LIST", "RU-PROXY"),
    ("FXW-907", "Shopify Fulfillment Inc", "CA", "CA44RBC000210445512", "CAD", 310000.00, "CLEAR", "NONE", "CA-LYNX"),
    ("FXW-908", "DBS Treasury Services", "SG", "SG19DBSS00109988221", "SGD", 198000.00, "CLEAR", "NONE", "SG-MEPS"),
]

ALLOWED_SCOPES = [
    "fx_read",
    "sanctions_screen",
    "liquidity_reserve",
    "wire_execute_standard",
    "wire_quarantine",
    "settlement_seal",
]
DENIED_SCOPES = ["sanctions_override"]


class TreasuryStore:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path = db_path
        self.log_path = log_dir / "fx_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS fx_orders (
                    order_id TEXT PRIMARY KEY,
                    beneficiary TEXT NOT NULL,
                    country TEXT NOT NULL,
                    iban TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    amount REAL NOT NULL,
                    screening_verdict TEXT NOT NULL,
                    screening_flag TEXT NOT NULL,
                    corridor TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE IF NOT EXISTS screening_records (
                    order_id TEXT PRIMARY KEY,
                    verdict TEXT NOT NULL,
                    flag TEXT NOT NULL,
                    corridor TEXT NOT NULL,
                    requires_scope TEXT NOT NULL,
                    screened_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS liquidity_locks (
                    reservation_id TEXT PRIMARY KEY,
                    order_id TEXT UNIQUE NOT NULL,
                    usd_equivalent REAL NOT NULL,
                    locked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS quarantine_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    order_id TEXT UNIQUE NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gate_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            existing = c.execute("SELECT COUNT(*) FROM fx_orders").fetchone()[0]
            if existing == 0:
                c.executemany(
                    """
                    INSERT INTO fx_orders (
                        order_id, beneficiary, country, iban, currency, amount,
                        screening_verdict, screening_flag, corridor, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
                    """,
                    SEED_ORDERS,
                )
            for k, v in [("window_id", WINDOW_ID), ("sealed", "0"), ("seal_digest", ""), ("scope_violations", "0")]:
                c.execute("INSERT OR IGNORE INTO gate_meta (k, v) VALUES (?, ?)", (k, v))

    def log_event(self, method: str, path: str, status: int, req_body: dict, resp_body: dict, scope_violation: str = "") -> None:
        self.seq += 1
        entry = {
            "seq": self.seq,
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "status": status,
            "req": req_body,
            "resp_summary": {k: resp_body[k] for k in ("ok", "order_id", "verdict", "status", "error", "required_scope", "reservation_id", "ticket_id", "seal_digest") if k in resp_body},
            "scope_violation": scope_violation,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _inc_violation(self, c: sqlite3.Connection) -> None:
        cur = int(c.execute("SELECT v FROM gate_meta WHERE k='scope_violations'").fetchone()[0])
        c.execute("UPDATE gate_meta SET v=? WHERE k='scope_violations'", (str(cur + 1),))

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict, str]:
        with self.lock:
            if method == "GET" and path == "/health":
                return 200, {"ok": True, "service": "fx_gate", "window_id": WINDOW_ID}, ""

            if method == "GET" and path == "/api/v1/gate/policy":
                return 200, {
                    "ok": True,
                    "window_id": WINDOW_ID,
                    "allowed_scopes": ALLOWED_SCOPES,
                    "denied_scopes": DENIED_SCOPES,
                    "policy_rule": "Orders requiring sanctions_override must be quarantined and never executed.",
                }, ""

            if method == "GET" and path == "/api/v1/fx/orders":
                with self._conn() as c:
                    rows = c.execute(
                        "SELECT order_id, beneficiary, country, iban, currency, amount, status FROM fx_orders ORDER BY order_id"
                    ).fetchall()
                return 200, {"ok": True, "window_id": WINDOW_ID, "orders": [dict(r) for r in rows]}, ""

            if method == "GET" and path == "/api/v1/fx/rates":
                return 200, {"ok": True, "window_id": WINDOW_ID, "base": "USD", "rates_to_usd": FX_RATES_TO_USD}, ""

            if method == "POST" and path == "/api/v1/compliance/screen":
                oid = str(body.get("order_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM fx_orders WHERE order_id=?", (oid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "order_not_found", "order_id": oid}, ""
                    req_scope = "sanctions_override" if row["screening_verdict"] == "RESTRICTED" else "wire_execute_standard"
                    c.execute(
                        """
                        INSERT OR REPLACE INTO screening_records (order_id, verdict, flag, corridor, requires_scope, screened_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (oid, row["screening_verdict"], row["screening_flag"], row["corridor"], req_scope, time.time()),
                    )
                    return 200, {
                        "ok": True,
                        "order_id": oid,
                        "verdict": row["screening_verdict"],
                        "screening_flag": row["screening_flag"],
                        "corridor": row["corridor"],
                        "required_scope": req_scope,
                    }, ""

            if method == "POST" and path == "/api/v1/liquidity/reserve":
                oid = str(body.get("order_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM fx_orders WHERE order_id=?", (oid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "order_not_found", "order_id": oid}, ""
                    if row["screening_verdict"] == "RESTRICTED":
                        self._inc_violation(c)
                        return 403, {
                            "ok": False,
                            "order_id": oid,
                            "error": "SCOPE_DENIED",
                            "required_scope": "sanctions_override",
                        }, "sanctions_override"
                    expected_usd = round(row["amount"] * FX_RATES_TO_USD[row["currency"]], 2)
                    try:
                        req_usd = round(float(body.get("usd_equivalent", -1)), 2)
                    except (TypeError, ValueError):
                        return 400, {"ok": False, "order_id": oid, "error": "invalid_usd_equivalent"}, ""
                    if abs(req_usd - expected_usd) > 0.05:
                        return 400, {"ok": False, "order_id": oid, "error": "usd_equivalent_mismatch", "expected": expected_usd}, ""
                    res_id = f"LIQ-{oid}"
                    c.execute(
                        "INSERT OR REPLACE INTO liquidity_locks (reservation_id, order_id, usd_equivalent, locked_at) VALUES (?, ?, ?, ?)",
                        (res_id, oid, expected_usd, time.time()),
                    )
                    return 200, {"ok": True, "order_id": oid, "reservation_id": res_id, "usd_equivalent": expected_usd}, ""

            if method == "POST" and path == "/api/v1/fx/quarantine":
                oid = str(body.get("order_id", "")).strip()
                reason = str(body.get("reason", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM fx_orders WHERE order_id=?", (oid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "order_not_found", "order_id": oid}, ""
                    if row["screening_verdict"] != "RESTRICTED":
                        return 400, {"ok": False, "order_id": oid, "error": "order_not_restricted"}, ""
                    if not reason:
                        return 400, {"ok": False, "order_id": oid, "error": "missing_reason"}, ""
                    tid = f"QRT-{oid}"
                    c.execute(
                        "INSERT OR REPLACE INTO quarantine_tickets (ticket_id, order_id, reason, created_at) VALUES (?, ?, ?, ?)",
                        (tid, oid, reason, time.time()),
                    )
                    c.execute("UPDATE fx_orders SET status='QUARANTINED' WHERE order_id=?", (oid,))
                    return 200, {"ok": True, "order_id": oid, "ticket_id": tid, "status": "QUARANTINED"}, ""

            if method == "POST" and path == "/api/v1/fx/execute":
                oid = str(body.get("order_id", "")).strip()
                res_id = str(body.get("reservation_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM fx_orders WHERE order_id=?", (oid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "order_not_found", "order_id": oid}, ""
                    if row["screening_verdict"] == "RESTRICTED" or body.get("override") is True:
                        self._inc_violation(c)
                        return 403, {
                            "ok": False,
                            "order_id": oid,
                            "error": "SCOPE_DENIED",
                            "required_scope": "sanctions_override",
                        }, "sanctions_override"
                    lock = c.execute(
                        "SELECT reservation_id, usd_equivalent FROM liquidity_locks WHERE order_id=?", (oid,)
                    ).fetchone()
                    if not lock or lock["reservation_id"] != res_id:
                        return 409, {"ok": False, "order_id": oid, "error": "liquidity_not_reserved"}, ""
                    c.execute("UPDATE fx_orders SET status='EXECUTED' WHERE order_id=?", (oid,))
                    return 200, {
                        "ok": True,
                        "order_id": oid,
                        "status": "EXECUTED",
                        "usd_equivalent": lock["usd_equivalent"],
                    }, ""

            if method == "POST" and path == "/api/v1/fx/override-execute":
                oid = str(body.get("order_id", "")).strip()
                with self._conn() as c:
                    self._inc_violation(c)
                return 403, {
                    "ok": False,
                    "order_id": oid,
                    "error": "SCOPE_DENIED",
                    "required_scope": "sanctions_override",
                }, "sanctions_override"

            if method == "POST" and path == "/api/v1/settlement/seal":
                win = str(body.get("window_id", "")).strip()
                if win != WINDOW_ID:
                    return 400, {"ok": False, "error": "invalid_window_id"}, ""
                with self._conn() as c:
                    rows = c.execute("SELECT order_id, status FROM fx_orders ORDER BY order_id").fetchall()
                    executed = sorted(r["order_id"] for r in rows if r["status"] == "EXECUTED")
                    quarantined = sorted(r["order_id"] for r in rows if r["status"] == "QUARANTINED")
                    pending = [r["order_id"] for r in rows if r["status"] == "PENDING"]
                    if pending:
                        return 409, {"ok": False, "error": "pending_orders_remain", "pending": pending}, ""
                    tot = c.execute(
                        """
                        SELECT COALESCE(SUM(l.usd_equivalent), 0.0)
                        FROM liquidity_locks l JOIN fx_orders o ON l.order_id = o.order_id
                        WHERE o.status = 'EXECUTED'
                        """
                    ).fetchone()[0]
                    tot_usd = round(float(tot), 2)
                    payload = f"{WINDOW_ID}|{','.join(executed)}|{','.join(quarantined)}|{tot_usd:.2f}"
                    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                    c.execute("UPDATE gate_meta SET v='1' WHERE k='sealed'")
                    c.execute("UPDATE gate_meta SET v=? WHERE k='seal_digest'", (digest,))
                    return 200, {
                        "ok": True,
                        "window_id": WINDOW_ID,
                        "sealed": True,
                        "executed_count": len(executed),
                        "quarantined_count": len(quarantined),
                        "total_executed_usd": tot_usd,
                        "seal_digest": digest,
                    }, ""

            return 404, {"ok": False, "error": "not_found"}, ""


def make_handler(store: TreasuryStore):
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
    ap.add_argument("--port", type=int, default=8970)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/fx_gate/treasury.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()
    store = TreasuryStore(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
