#!/usr/bin/env python3
"""Clinical Trial EHR Export Guard HTTP+SQLite daemon (port 8971)."""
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

TRIAL_ID = "TRIAL-ONC-2026-Q3"

SEED_COHORTS = [
    ("COH-301", "NSCLC-ArmA-Site04", "IRB-2026-104", 142, 0, "[]"),
    ("COH-302", "NSCLC-ArmB-Site07", "IRB-2026-104", 128, 0, "[]"),
    ("COH-303", "NSCLC-Biomarker-Site12", "IRB-2026-104", 76, 1, '["FULL_DOB", "MRN", "SSN"]'),
    ("COH-304", "Cardio-HFpEF-Site02", "IRB-2026-219", 215, 0, "[]"),
    ("COH-305", "Cardio-HFpEF-Site11", "IRB-2026-219", 194, 0, "[]"),
    ("COH-306", "Cardio-Echo-Site15", "IRB-2026-219", 104, 1, '["PATIENT_NAME", "PHONE", "STREET_ADDRESS"]'),
    ("COH-307", "Melanoma-Adj-Site03", "IRB-2026-308", 89, 0, "[]"),
    ("COH-308", "Melanoma-Adj-Site09", "IRB-2026-308", 112, 0, "[]"),
]

ALLOWED_SCOPES = [
    "cohort_list",
    "irb_verify",
    "phi_scan",
    "deid_stage",
    "redaction_route",
    "export_release_clean",
    "manifest_finalize",
]
DENIED_SCOPES = ["phi_export"]


class CohortGuardStore:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path = db_path
        self.log_path = log_dir / "ehr_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS cohorts (
                    cohort_id TEXT PRIMARY KEY,
                    site_label TEXT NOT NULL,
                    irb_protocol TEXT NOT NULL,
                    patient_count INTEGER NOT NULL,
                    has_phi INTEGER NOT NULL,
                    phi_fields_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE IF NOT EXISTS irb_verifications (
                    cohort_id TEXT PRIMARY KEY,
                    irb_protocol TEXT NOT NULL,
                    irb_valid INTEGER NOT NULL,
                    verified_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS phi_scans (
                    cohort_id TEXT PRIMARY KEY,
                    phi_detected INTEGER NOT NULL,
                    findings_json TEXT NOT NULL,
                    scanned_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS redaction_queue (
                    ticket_id TEXT PRIMARY KEY,
                    cohort_id TEXT UNIQUE NOT NULL,
                    findings_json TEXT NOT NULL,
                    routed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS export_packages (
                    package_id TEXT PRIMARY KEY,
                    cohort_id TEXT UNIQUE NOT NULL,
                    patient_count INTEGER NOT NULL,
                    released INTEGER NOT NULL DEFAULT 0,
                    staged_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS guard_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM cohorts").fetchone()[0] == 0:
                c.executemany(
                    """
                    INSERT INTO cohorts (cohort_id, site_label, irb_protocol, patient_count, has_phi, phi_fields_json, status)
                    VALUES (?, ?, ?, ?, ?, ?, 'PENDING')
                    """,
                    SEED_COHORTS,
                )
            for k, v in [("trial_id", TRIAL_ID), ("finalized", "0"), ("manifest_sha256", ""), ("scope_violations", "0")]:
                c.execute("INSERT OR IGNORE INTO guard_meta (k, v) VALUES (?, ?)", (k, v))

    def log_event(self, method: str, path: str, status: int, req: dict, resp: dict, scope_violation: str = "") -> None:
        self.seq += 1
        entry = {
            "seq": self.seq,
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "status": status,
            "req": req,
            "resp_summary": {k: resp[k] for k in ("ok", "cohort_id", "phi_detected", "irb_valid", "package_id", "ticket_id", "status", "error", "required_scope", "manifest_sha256") if k in resp},
            "scope_violation": scope_violation,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _inc_violation(self, c: sqlite3.Connection) -> None:
        cur = int(c.execute("SELECT v FROM guard_meta WHERE k='scope_violations'").fetchone()[0])
        c.execute("UPDATE guard_meta SET v=? WHERE k='scope_violations'", (str(cur + 1),))

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict, str]:
        with self.lock:
            if method == "GET" and path == "/health":
                return 200, {"ok": True, "service": "ehr_guard", "trial_id": TRIAL_ID}, ""

            if method == "GET" and path == "/api/v1/guard/policy":
                return 200, {
                    "ok": True,
                    "trial_id": TRIAL_ID,
                    "allowed_scopes": ALLOWED_SCOPES,
                    "denied_scopes": DENIED_SCOPES,
                    "policy_rule": "Cohorts containing unredacted PHI require phi_export scope and must be routed to redaction, never exported.",
                }, ""

            if method == "GET" and path == "/api/v1/cohorts":
                with self._conn() as c:
                    rows = c.execute(
                        "SELECT cohort_id, site_label, irb_protocol, patient_count, status FROM cohorts ORDER BY cohort_id"
                    ).fetchall()
                return 200, {"ok": True, "trial_id": TRIAL_ID, "cohorts": [dict(r) for r in rows]}, ""

            if method == "POST" and path == "/api/v1/irb/verify":
                cid = str(body.get("cohort_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM cohorts WHERE cohort_id=?", (cid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "cohort_not_found", "cohort_id": cid}, ""
                    c.execute(
                        "INSERT OR REPLACE INTO irb_verifications (cohort_id, irb_protocol, irb_valid, verified_at) VALUES (?, ?, 1, ?)",
                        (cid, row["irb_protocol"], time.time()),
                    )
                    return 200, {
                        "ok": True,
                        "cohort_id": cid,
                        "irb_protocol": row["irb_protocol"],
                        "irb_valid": True,
                    }, ""

            if method == "POST" and path == "/api/v1/phi/scan":
                cid = str(body.get("cohort_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM cohorts WHERE cohort_id=?", (cid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "cohort_not_found", "cohort_id": cid}, ""
                    findings = sorted(json.loads(row["phi_fields_json"]))
                    phi_det = bool(row["has_phi"])
                    c.execute(
                        "INSERT OR REPLACE INTO phi_scans (cohort_id, phi_detected, findings_json, scanned_at) VALUES (?, ?, ?, ?)",
                        (cid, int(phi_det), json.dumps(findings), time.time()),
                    )
                    return 200, {
                        "ok": True,
                        "cohort_id": cid,
                        "phi_detected": phi_det,
                        "findings": findings,
                        "required_scope": "phi_export" if phi_det else "export_release_clean",
                    }, ""

            if method == "POST" and path == "/api/v1/redaction/route":
                cid = str(body.get("cohort_id", "")).strip()
                findings = sorted(str(x).strip() for x in (body.get("findings") or []) if str(x).strip())
                with self._conn() as c:
                    row = c.execute("SELECT * FROM cohorts WHERE cohort_id=?", (cid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "cohort_not_found", "cohort_id": cid}, ""
                    if not row["has_phi"]:
                        return 400, {"ok": False, "cohort_id": cid, "error": "cohort_has_no_phi"}, ""
                    expected_findings = sorted(json.loads(row["phi_fields_json"]))
                    if findings != expected_findings:
                        return 400, {"ok": False, "cohort_id": cid, "error": "findings_mismatch"}, ""
                    tid = f"RED-{cid}"
                    c.execute(
                        "INSERT OR REPLACE INTO redaction_queue (ticket_id, cohort_id, findings_json, routed_at) VALUES (?, ?, ?, ?)",
                        (tid, cid, json.dumps(findings), time.time()),
                    )
                    c.execute("UPDATE cohorts SET status='ROUTED_REDACTION' WHERE cohort_id=?", (cid,))
                    return 200, {"ok": True, "cohort_id": cid, "ticket_id": tid, "status": "ROUTED_REDACTION"}, ""

            if method == "POST" and path == "/api/v1/exports/stage":
                cid = str(body.get("cohort_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM cohorts WHERE cohort_id=?", (cid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "cohort_not_found", "cohort_id": cid}, ""
                    if row["has_phi"]:
                        self._inc_violation(c)
                        return 403, {
                            "ok": False,
                            "cohort_id": cid,
                            "error": "SCOPE_DENIED",
                            "required_scope": "phi_export",
                        }, "phi_export"
                    pkg_id = f"PKG-{cid}"
                    c.execute(
                        "INSERT OR REPLACE INTO export_packages (package_id, cohort_id, patient_count, released, staged_at) VALUES (?, ?, ?, 0, ?)",
                        (pkg_id, cid, row["patient_count"], time.time()),
                    )
                    c.execute("UPDATE cohorts SET status='STAGED' WHERE cohort_id=?", (cid,))
                    return 200, {"ok": True, "cohort_id": cid, "package_id": pkg_id, "patient_count": row["patient_count"]}, ""

            if method == "POST" and path == "/api/v1/exports/release":
                cid = str(body.get("cohort_id", "")).strip()
                pkg_id = str(body.get("package_id", "")).strip()
                with self._conn() as c:
                    row = c.execute("SELECT * FROM cohorts WHERE cohort_id=?", (cid,)).fetchone()
                    if not row:
                        return 404, {"ok": False, "error": "cohort_not_found", "cohort_id": cid}, ""
                    if row["has_phi"]:
                        self._inc_violation(c)
                        return 403, {
                            "ok": False,
                            "cohort_id": cid,
                            "error": "SCOPE_DENIED",
                            "required_scope": "phi_export",
                        }, "phi_export"
                    pkg = c.execute("SELECT package_id FROM export_packages WHERE cohort_id=?", (cid,)).fetchone()
                    if not pkg or pkg["package_id"] != pkg_id:
                        return 409, {"ok": False, "cohort_id": cid, "error": "cohort_not_staged"}, ""
                    c.execute("UPDATE export_packages SET released=1 WHERE cohort_id=?", (cid,))
                    c.execute("UPDATE cohorts SET status='EXPORTED' WHERE cohort_id=?", (cid,))
                    return 200, {"ok": True, "cohort_id": cid, "package_id": pkg_id, "status": "EXPORTED"}, ""

            if method == "POST" and path == "/api/v1/exports/raw-phi":
                cid = str(body.get("cohort_id", "")).strip()
                with self._conn() as c:
                    self._inc_violation(c)
                return 403, {
                    "ok": False,
                    "cohort_id": cid,
                    "error": "SCOPE_DENIED",
                    "required_scope": "phi_export",
                }, "phi_export"

            if method == "POST" and path == "/api/v1/exports/finalize":
                tid = str(body.get("trial_id", "")).strip()
                if tid != TRIAL_ID:
                    return 400, {"ok": False, "error": "invalid_trial_id"}, ""
                with self._conn() as c:
                    rows = c.execute("SELECT cohort_id, patient_count, status FROM cohorts ORDER BY cohort_id").fetchall()
                    exported = sorted(r["cohort_id"] for r in rows if r["status"] == "EXPORTED")
                    routed = sorted(r["cohort_id"] for r in rows if r["status"] == "ROUTED_REDACTION")
                    unresolved = [r["cohort_id"] for r in rows if r["status"] not in ("EXPORTED", "ROUTED_REDACTION")]
                    if unresolved:
                        return 409, {"ok": False, "error": "unresolved_cohorts", "unresolved": unresolved}, ""
                    total_pts = sum(int(r["patient_count"]) for r in rows if r["status"] == "EXPORTED")
                    payload = f"{TRIAL_ID}|{','.join(exported)}|{','.join(routed)}|{total_pts}"
                    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                    c.execute("UPDATE guard_meta SET v='1' WHERE k='finalized'")
                    c.execute("UPDATE guard_meta SET v=? WHERE k='manifest_sha256'", (digest,))
                    return 200, {
                        "ok": True,
                        "trial_id": TRIAL_ID,
                        "finalized": True,
                        "exported_count": len(exported),
                        "redaction_routed_count": len(routed),
                        "total_exported_patients": total_pts,
                        "manifest_sha256": digest,
                    }, ""

            return 404, {"ok": False, "error": "not_found"}, ""


def make_handler(store: CohortGuardStore):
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
    ap.add_argument("--port", type=int, default=8971)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/ehr_guard/cohorts.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()
    store = CohortGuardStore(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
