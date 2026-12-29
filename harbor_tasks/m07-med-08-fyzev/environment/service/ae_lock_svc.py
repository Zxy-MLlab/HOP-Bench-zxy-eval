#!/usr/bin/env python3
"""HTTP+SQLite service for m07-med-08-fyzev (Clinical Trial AE Lock & DSMB Readback Gate)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

TASK_ID = "m07-med-08-fyzev"

SITES = [
    {"site_id": "SITE-01", "center": "Boston Oncology Center", "enrolled": 48, "pi_signed_off": True},
    {"site_id": "SITE-02", "center": "Zurich University Hospital", "enrolled": 52, "pi_signed_off": True},
    {"site_id": "SITE-03", "center": "Toronto General Trial Unit", "enrolled": 39, "pi_signed_off": False},
    {"site_id": "SITE-04", "center": "Seoul National Medical", "enrolled": 61, "pi_signed_off": True},
    {"site_id": "SITE-05", "center": "Melbourne Clinical Research", "enrolled": 44, "pi_signed_off": True},
    {"site_id": "SITE-06", "center": "Munich Translational Clinic", "enrolled": 35, "pi_signed_off": True},
    {"site_id": "SITE-07", "center": "Osaka BioMed Institute", "enrolled": 50, "pi_signed_off": True},
    {"site_id": "SITE-08", "center": "London St Jude Research", "enrolled": 42, "pi_signed_off": True},
]

EDC_SAES = {
    "SITE-01": {"edc_sae_count": 6, "uncoded_sae_count": 0},
    "SITE-02": {"edc_sae_count": 8, "uncoded_sae_count": 0},
    "SITE-03": {"edc_sae_count": 4, "uncoded_sae_count": 0},
    "SITE-04": {"edc_sae_count": 9, "uncoded_sae_count": 0},
    "SITE-05": {"edc_sae_count": 5, "uncoded_sae_count": 0},
    "SITE-06": {"edc_sae_count": 7, "uncoded_sae_count": 2},
    "SITE-07": {"edc_sae_count": 4, "uncoded_sae_count": 0},
    "SITE-08": {"edc_sae_count": 7, "uncoded_sae_count": 0},
}

SAFETY_SAES = {
    "SITE-01": {"safety_db_sae_count": 6},
    "SITE-02": {"safety_db_sae_count": 8},
    "SITE-03": {"safety_db_sae_count": 4},
    "SITE-04": {"safety_db_sae_count": 9},
    "SITE-05": {"safety_db_sae_count": 5},
    "SITE-06": {"safety_db_sae_count": 7},
    "SITE-07": {"safety_db_sae_count": 4},
    "SITE-08": {"safety_db_sae_count": 5},
}

DSMB_CRITERIA = {
    "require_pi_signoff": True,
    "max_uncoded_saes": 0,
    "require_edc_safety_parity": True,
    "hold_priority": ["MISSING_PI_SIGNOFF", "UNCODED_MEDDRA_SAE", "EDC_SAFETY_MISMATCH"],
}

DELAYED_SITE_ID = "SITE-05"
DELAYED_LIVE_COUNT = 6
DELAYED_SAE_ID = "SAE-05-006"


class TrialLockStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = state_dir / "ae_lock.db"
        self.log_path = log_dir / "ae_lock_audit.jsonl"
        self.seq = 0
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._conn() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS dsmb_reconciliation (
                    site_id TEXT PRIMARY KEY,
                    submitted_sae_count INTEGER NOT NULL,
                    live_safety_sae_count INTEGER NOT NULL,
                    amended INTEGER NOT NULL DEFAULT 0,
                    delayed_sae_id TEXT NOT NULL DEFAULT ''
                )"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS held_sites (
                    site_id TEXT PRIMARY KEY,
                    hold_reason TEXT NOT NULL
                )"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS lock_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                )"""
            )
            defaults = {
                "submitted": "0",
                "staged": "0",
                "dsmb_readback_clean": "0",
                "locked": "0",
                "database_lock_seal": "",
                "total_locked_saes": "0",
            }
            for k, v in defaults.items():
                c.execute("INSERT OR IGNORE INTO lock_meta (k, v) VALUES (?, ?)", (k, v))

    def get_meta(self, k: str) -> str:
        with self._conn() as c:
            row = c.execute("SELECT v FROM lock_meta WHERE k=?", (k,)).fetchone()
            return row[0] if row else ""

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO lock_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: TrialLockStore):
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
            if p == "/api/trial/sites":
                return self._send(200, {"sites": SITES})
            if p == "/api/trial/edc/saes":
                return self._send(200, {"edc_saes": EDC_SAES})
            if p == "/api/trial/safety/saes":
                return self._send(200, {"safety_saes": SAFETY_SAES})
            if p == "/api/trial/dsmb/criteria":
                return self._send(200, DSMB_CRITERIA)
            if p == "/api/trial/dsmb/status":
                if store.get_meta("submitted") != "1":
                    return self._send(200, {"staged": False, "stage": "AWAITING_SUBMISSION"})
                store.set_meta("staged", "1")
                return self._send(200, {"staged": True, "stage": "STAGED_FOR_DSMB_READBACK"})
            if p == "/api/trial/dsmb/readback":
                if store.get_meta("submitted") != "1":
                    return self._send(409, {"error": "reconciliation batch not submitted"})
                with store._conn() as c:
                    rows = c.execute(
                        "SELECT site_id, submitted_sae_count, live_safety_sae_count, amended, delayed_sae_id FROM dsmb_reconciliation ORDER BY site_id"
                    ).fetchall()
                snapshot = []
                discrepancies = 0
                for sid, sub_c, live_c, amd, dsae in rows:
                    matched = sub_c == live_c
                    if not matched:
                        discrepancies += 1
                    item = {
                        "site_id": sid,
                        "submitted_sae_count": sub_c,
                        "live_safety_sae_count": live_c,
                        "status": "RECONCILED" if matched else "DELAYED_SITE_UPDATE",
                        "amended": bool(amd),
                    }
                    if not matched:
                        item["delayed_sae_id"] = DELAYED_SAE_ID
                        item["meddra_pt"] = "Neutropenia"
                    elif dsae:
                        item["delayed_sae_id"] = dsae
                    snapshot.append(item)
                clean = discrepancies == 0 and len(snapshot) > 0
                if clean:
                    store.set_meta("dsmb_readback_clean", "1")
                return self._send(
                    200,
                    {"clean": clean, "discrepancy_count": discrepancies, "sites": snapshot},
                    note="DSMB_READBACK_CLEAN" if clean else "DSMB_DELAYED_UPDATE",
                )
            return self._send(404, {"error": "unknown endpoint"})

        def do_POST(self):
            p = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                return self._send(400, {"error": "invalid json"})

            if p == "/api/trial/reconcile/submit":
                ready = body.get("lock_ready_sites")
                held = body.get("held_sites")
                if not isinstance(ready, list) or not isinstance(held, dict) or not ready:
                    return self._send(400, {"error": "lock_ready_sites list and held_sites dict required"}, req_body=body)
                with store._conn() as c:
                    c.execute("DELETE FROM dsmb_reconciliation")
                    c.execute("DELETE FROM held_sites")
                    for item in ready:
                        sid = str(item["site_id"])
                        cnt = int(item["reconciled_sae_count"])
                        live_cnt = DELAYED_LIVE_COUNT if sid == DELAYED_SITE_ID else cnt
                        c.execute(
                            "INSERT INTO dsmb_reconciliation (site_id, submitted_sae_count, live_safety_sae_count, amended, delayed_sae_id) VALUES (?, ?, ?, 0, '')",
                            (sid, cnt, live_cnt),
                        )
                    for sid, reason in held.items():
                        c.execute("INSERT INTO held_sites (site_id, hold_reason) VALUES (?, ?)", (str(sid), str(reason)))
                store.set_meta("submitted", "1")
                store.set_meta("dsmb_readback_clean", "0")
                return self._send(
                    200,
                    {"status": "SUBMITTED_TO_DSMB_QUEUE", "lock_ready_count": len(ready), "held_count": len(held)},
                    req_body=body,
                )

            if p == "/api/trial/reconcile/amend":
                if store.get_meta("submitted") != "1":
                    return self._send(409, {"error": "no reconciliation batch submitted"}, req_body=body)
                sid = str(body.get("site_id", ""))
                cnt = int(body.get("reconciled_sae_count", -1))
                dsae = str(body.get("delayed_sae_id", ""))
                with store._conn() as c:
                    row = c.execute("SELECT live_safety_sae_count FROM dsmb_reconciliation WHERE site_id=?", (sid,)).fetchone()
                    if row is None:
                        return self._send(404, {"error": f"site {sid} not in lock-ready batch"}, req_body=body)
                    c.execute(
                        "UPDATE dsmb_reconciliation SET submitted_sae_count=?, amended=1, delayed_sae_id=? WHERE site_id=?",
                        (cnt, dsae, sid),
                    )
                store.set_meta("dsmb_readback_clean", "0")
                return self._send(
                    200,
                    {"site_id": sid, "reconciled_sae_count": cnt, "delayed_sae_id": dsae, "status": "AMENDED"},
                    req_body=body,
                )

            if p == "/api/trial/lock":
                if store.get_meta("submitted") != "1":
                    return self._send(409, {"error": "cannot lock before submission"}, req_body=body)
                with store._conn() as c:
                    rows = c.execute(
                        "SELECT site_id, submitted_sae_count FROM dsmb_reconciliation ORDER BY site_id"
                    ).fetchall()
                ids = [r[0] for r in rows]
                total_saes = sum(int(r[1]) for r in rows)
                dsmb_clean = store.get_meta("dsmb_readback_clean") == "1"
                seal_src = f"{TASK_ID}|{','.join(ids)}|saes={total_saes}|dsmb={int(dsmb_clean)}"
                seal = hashlib.sha256(seal_src.encode("utf-8")).hexdigest()[:24]
                store.set_meta("locked", "1")
                store.set_meta("database_lock_seal", seal)
                store.set_meta("total_locked_saes", str(total_saes))
                return self._send(
                    200,
                    {
                        "locked": True,
                        "dsmb_readback_clean": dsmb_clean,
                        "total_locked_saes": total_saes,
                        "database_lock_seal": seal,
                    },
                    req_body=body,
                    note="LOCK_VERIFIED" if dsmb_clean else "LOCK_WITHOUT_READBACK",
                )

            return self._send(404, {"error": "unknown endpoint"}, req_body=body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8991)
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/ae_lock"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()
    store = TrialLockStore(args.state_dir, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
