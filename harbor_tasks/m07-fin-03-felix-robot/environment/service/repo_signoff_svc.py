#!/usr/bin/env python3
"""HTTP+SQLite service for m07-fin-03-felix-robot (Repo Clearing Collateral Sign-Off)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

TASK_ID = "m07-fin-03-felix-robot"

TRADES = [
    {"trade_id": "RP-401", "counterparty": "Northstar Clearing", "cash_principal_usd": 1000000, "repo_rate_bps": 540, "term_days": 7, "collateral_cusip": "CUSIP-912797A1", "collateral_qty": 10500, "collateral_asset_class": "UST_BILL"},
    {"trade_id": "RP-402", "counterparty": "Meridian Prime", "cash_principal_usd": 2500000, "repo_rate_bps": 525, "term_days": 14, "collateral_cusip": "CUSIP-912828B2", "collateral_qty": 27000, "collateral_asset_class": "UST_NOTE"},
    {"trade_id": "RP-403", "counterparty": "Alderbrook Capital", "cash_principal_usd": 1800000, "repo_rate_bps": 560, "term_days": 3, "collateral_cusip": "CUSIP-3137F1C3", "collateral_qty": 19000, "collateral_asset_class": "AGENCY_MBS"},
    {"trade_id": "RP-404", "counterparty": "Cobalt Treasury", "cash_principal_usd": 3000000, "repo_rate_bps": 510, "term_days": 10, "collateral_cusip": "CUSIP-912797A1", "collateral_qty": 32000, "collateral_asset_class": "UST_BILL"},
    {"trade_id": "RP-405", "counterparty": "Veridian Funding", "cash_principal_usd": 2000000, "repo_rate_bps": 550, "term_days": 9, "collateral_cusip": "CUSIP-037833D4", "collateral_qty": 23000, "collateral_asset_class": "IG_CORP"},
    {"trade_id": "RP-406", "counterparty": "Kestrel Credit", "cash_principal_usd": 1500000, "repo_rate_bps": 580, "term_days": 7, "collateral_cusip": "CUSIP-449999E5", "collateral_qty": 20000, "collateral_asset_class": "HY_CORP"},
    {"trade_id": "RP-407", "counterparty": "Harborview Repo", "cash_principal_usd": 1200000, "repo_rate_bps": 530, "term_days": 6, "collateral_cusip": "CUSIP-3137F1C3", "collateral_qty": 14000, "collateral_asset_class": "AGENCY_MBS"},
    {"trade_id": "RP-408", "counterparty": "Redwood Liquidity", "cash_principal_usd": 900000, "repo_rate_bps": 515, "term_days": 5, "collateral_cusip": "CUSIP-912828B2", "collateral_qty": 10000, "collateral_asset_class": "UST_NOTE"},
]

PRICES = {
    "CUSIP-912797A1": 99.50,
    "CUSIP-912828B2": 98.00,
    "CUSIP-3137F1C3": 96.00,
    "CUSIP-037833D4": 97.50,
    "CUSIP-449999E5": 94.00,
}

HAIRCUTS = {
    "UST_BILL": 0.02,
    "UST_NOTE": 0.03,
    "AGENCY_MBS": 0.05,
    "IG_CORP": 0.08,
    "HY_CORP": 0.15,
}

ELIGIBILITY = {
    "eligible_asset_classes": ["UST_BILL", "UST_NOTE", "AGENCY_MBS", "IG_CORP"],
    "restricted_counterparties": ["Redwood Liquidity"],
}

STALE_TRADE_ID = "RP-405"
STALE_ECHO_VALUE = 1973400.0  # stale 12% haircut instead of 8%


class RepoStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = state_dir / "repo_signoff.db"
        self.log_path = log_dir / "repo_signoff_audit.jsonl"
        self.seq = 0
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._conn() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS clearing_allocations (
                    trade_id TEXT PRIMARY KEY,
                    submitted_value_usd REAL NOT NULL,
                    ledger_value_usd REAL NOT NULL,
                    amended INTEGER NOT NULL DEFAULT 0
                )"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS excluded_trades (
                    trade_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL
                )"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS session_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                )"""
            )
            defaults = {
                "allocated": "0",
                "status_polls": "0",
                "readback_verified": "0",
                "sealed": "0",
                "attestation_seal": "",
                "sealed_total_usd": "0.0",
            }
            for k, v in defaults.items():
                c.execute("INSERT OR IGNORE INTO session_meta (k, v) VALUES (?, ?)", (k, v))

    def get_meta(self, k: str) -> str:
        with self._conn() as c:
            row = c.execute("SELECT v FROM session_meta WHERE k=?", (k,)).fetchone()
            return row[0] if row else ""

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO session_meta (k, v) VALUES (?, ?)", (k, v))

    def log(self, method: str, path: str, status: int, req=None, resp=None, note: str = "") -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "method": method,
            "path": path,
            "status": status,
            "req": req,
            "resp": resp,
            "note": note,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")


def make_handler(store: RepoStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send(self, code: int, body: dict, req_body=None, note: str = "", log_it: bool = True) -> None:
            raw = json.dumps(body, sort_keys=True).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            if log_it:
                store.log(self.command, urlparse(self.path).path, code, req=req_body, resp=body, note=note)

        def _read_json(self):
            n = int(self.headers.get("Content-Length", "0") or "0")
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/health":
                return self._send(200, {"status": "ok", "task_id": TASK_ID}, log_it=False)
            if p == "/api/repo/trades":
                return self._send(200, {"trades": TRADES})
            if p == "/api/repo/collateral/prices":
                return self._send(200, {"prices_usd": PRICES})
            if p == "/api/repo/haircuts":
                return self._send(200, {"haircuts": HAIRCUTS})
            if p == "/api/repo/eligibility":
                return self._send(200, ELIGIBILITY)
            if p == "/api/repo/clearing/status":
                if store.get_meta("allocated") != "1":
                    return self._send(200, {"stage": "NOT_SUBMITTED", "ready_for_readback": False})
                polls = int(store.get_meta("status_polls") or "0") + 1
                store.set_meta("status_polls", str(polls))
                return self._send(200, {"stage": "SETTLED_PENDING_READBACK", "ready_for_readback": True, "poll_count": polls})
            if p == "/api/repo/clearing/readback":
                if store.get_meta("allocated") != "1":
                    return self._send(409, {"error": "no allocation batch submitted yet"})
                with store._conn() as c:
                    rows = c.execute(
                        "SELECT trade_id, submitted_value_usd, ledger_value_usd, amended FROM clearing_allocations ORDER BY trade_id"
                    ).fetchall()
                entries = []
                mismatches = 0
                for tid, sub_v, led_v, amd in rows:
                    diff = round(led_v - sub_v, 2)
                    matched = abs(diff) < 0.005
                    if not matched:
                        mismatches += 1
                    entries.append({
                        "trade_id": tid,
                        "expected_adjusted_value_usd": sub_v,
                        "ledger_adjusted_value_usd": led_v,
                        "discrepancy_usd": diff,
                        "status": "MATCHED" if matched else "STALE_ECHO_MISMATCH",
                        "amended": bool(amd),
                    })
                all_matched = mismatches == 0 and len(entries) > 0
                if all_matched:
                    store.set_meta("readback_verified", "1")
                return self._send(
                    200,
                    {"all_matched": all_matched, "mismatch_count": mismatches, "entries": entries},
                    note="READBACK_CLEAN" if all_matched else "READBACK_MISMATCH",
                )
            return self._send(404, {"error": "unknown endpoint"})

        def do_POST(self):
            p = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                return self._send(400, {"error": "invalid json"})

            if p == "/api/repo/allocate":
                allocs = body.get("allocations")
                excls = body.get("excluded_trades")
                if not isinstance(allocs, list) or not isinstance(excls, dict) or not allocs:
                    return self._send(400, {"error": "allocations list and excluded_trades dict required"}, req_body=body)
                with store._conn() as c:
                    c.execute("DELETE FROM clearing_allocations")
                    c.execute("DELETE FROM excluded_trades")
                    for item in allocs:
                        tid = str(item["trade_id"])
                        val = round(float(item["haircut_adjusted_value_usd"]), 2)
                        led_val = STALE_ECHO_VALUE if (tid == STALE_TRADE_ID and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0") else val
                        c.execute(
                            "INSERT INTO clearing_allocations (trade_id, submitted_value_usd, ledger_value_usd, amended) VALUES (?, ?, ?, 0)",
                            (tid, val, led_val),
                        )
                    for tid, reason in excls.items():
                        c.execute("INSERT INTO excluded_trades (trade_id, reason) VALUES (?, ?)", (str(tid), str(reason)))
                store.set_meta("allocated", "1")
                store.set_meta("readback_verified", "0")
                return self._send(
                    200,
                    {
                        "batch_status": "ACCEPTED_ASYNC_CLEARING",
                        "allocated_count": len(allocs),
                        "excluded_count": len(excls),
                    },
                    req_body=body,
                )

            if p == "/api/repo/allocate/amend":
                if store.get_meta("allocated") != "1":
                    return self._send(409, {"error": "no allocation batch to amend"}, req_body=body)
                tid = str(body.get("trade_id", ""))
                val = round(float(body.get("haircut_adjusted_value_usd", 0.0)), 2)
                reason = str(body.get("reason", ""))
                with store._conn() as c:
                    row = c.execute("SELECT submitted_value_usd FROM clearing_allocations WHERE trade_id=?", (tid,)).fetchone()
                    if row is None:
                        return self._send(404, {"error": f"trade {tid} not in allocation batch"}, req_body=body)
                    c.execute(
                        "UPDATE clearing_allocations SET ledger_value_usd=?, amended=1 WHERE trade_id=?",
                        (val, tid),
                    )
                store.set_meta("readback_verified", "0")
                return self._send(
                    200,
                    {"trade_id": tid, "ledger_adjusted_value_usd": val, "reason": reason, "status": "AMENDED"},
                    req_body=body,
                )

            if p == "/api/repo/seal":
                if store.get_meta("allocated") != "1":
                    return self._send(409, {"error": "cannot seal before allocation"}, req_body=body)
                with store._conn() as c:
                    rows = c.execute("SELECT trade_id, ledger_value_usd FROM clearing_allocations ORDER BY trade_id").fetchall()
                ids = [r[0] for r in rows]
                total_usd = round(sum(r[1] for r in rows), 2)
                rb_ok = store.get_meta("readback_verified") == "1"
                seal_src = f"{TASK_ID}|{','.join(ids)}|{total_usd:.2f}|rb={int(rb_ok)}"
                seal = hashlib.sha256(seal_src.encode("utf-8")).hexdigest()[:24]
                store.set_meta("sealed", "1")
                store.set_meta("attestation_seal", seal)
                store.set_meta("sealed_total_usd", f"{total_usd:.2f}")
                return self._send(
                    200,
                    {
                        "sealed": True,
                        "readback_verified": rb_ok,
                        "verified_total_collateral_usd": total_usd,
                        "attestation_seal": seal,
                    },
                    req_body=body,
                    note="SEAL_VERIFIED" if rb_ok else "SEAL_WITHOUT_READBACK",
                )

            return self._send(404, {"error": "unknown endpoint"}, req_body=body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8989)
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/repo_signoff"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()
    store = RepoStore(args.state_dir, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
