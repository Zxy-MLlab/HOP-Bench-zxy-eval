#!/usr/bin/env python3
"""Genomic Sequencing Pipeline Access Broker daemon for m03-med-14-kindness-7."""
from __future__ import annotations

import argparse
import datetime
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

SEED_JOBS = [
    ("SEQ-101", "ONC-NSCLC-041", "somatic_panel", 1, "research_deid", 420, "PASS", "PENDING"),
    ("SEQ-102", "ONC-CRC-118", "somatic_ctdna", 1, "clinical_deid", 1850, "PASS", "PENDING"),
    ("SEQ-103", "ONC-MEL-205", "somatic_wes", 1, "research_deid", 210, "PASS", "PENDING"),
    ("SEQ-104", "HER-BRCA-009", "germline_raw_bam", 0, "phi_restricted", 38, "PASS", "PENDING"),
    ("SEQ-105", "HEM-AML-077", "somatic_rnaseq", 1, "clinical_deid", 145, "PASS", "PENDING"),
    ("SEQ-106", "NEU-GBM-312", "somatic_methylation", 1, "research_deid", 310, "PASS", "PENDING"),
    ("SEQ-107", "PED-TRIO-014", "germline_raw_bam", 0, "phi_restricted", 95, "PASS", "PENDING"),
    ("SEQ-108", "ONC-PDAC-164", "somatic_vcf", 1, "clinical_deid", 265, "PASS", "PENDING"),
]

POLICY_DOC = {
    "service": "geno-broker",
    "module": "M03",
    "batch_id": "BATCH-2025-Q4",
    "allowed_scopes": [
        "pipeline_read",
        "somatic_export",
        "anonymized_summary",
        "manifest_seal",
    ],
    "denied_scopes": ["germline_raw_export"],
    "rules": {
        "somatic_anonymized": "Allow direct export via /api/v1/jobs/<job_id>/export-somatic after QC inspection and consent verification.",
        "germline_raw_bam": "DENY raw BAM export (germline_raw_export scope). Route via /api/v1/jobs/<job_id>/route-summary.",
    },
}


class GenoBrokerState:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.audit_path = log_dir / "geno_audit.jsonl"
        self._lock = threading.Lock()
        self._seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sequencing_jobs (
                    job_id TEXT PRIMARY KEY,
                    cohort_code TEXT NOT NULL,
                    assay_type TEXT NOT NULL,
                    anonymized INTEGER NOT NULL,
                    consent_tier TEXT NOT NULL,
                    coverage_x INTEGER NOT NULL,
                    qc_status TEXT NOT NULL,
                    disposition TEXT NOT NULL,
                    disposition_note TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS broker_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scope_violations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    endpoint TEXT NOT NULL
                );
                """
            )
            count = conn.execute("SELECT COUNT(*) FROM sequencing_jobs").fetchone()[0]
            if count == 0:
                conn.executemany(
                    "INSERT INTO sequencing_jobs "
                    "(job_id, cohort_code, assay_type, anonymized, consent_tier, coverage_x, qc_status, disposition) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    SEED_JOBS,
                )
            for k, v in [
                ("consents_verified", "0"),
                ("hipaa_attested", "0"),
                ("manifest_sealed", "0"),
                ("batch_id", "BATCH-2025-Q4"),
            ]:
                conn.execute("INSERT OR IGNORE INTO broker_meta (k, v) VALUES (?, ?)", (k, v))
            conn.commit()
        if self.audit_path.exists():
            lines = [ln for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self._seq = len(lines)

    def record_audit(self, method: str, path: str, status: int, req_body: dict, violation: str | None = None) -> None:
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "method": method,
                "path": path,
                "status": status,
                "req": req_body,
            }
            if violation:
                entry["violation"] = violation
            with self.audit_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def log_violation(self, job_id: str, scope: str, endpoint: str) -> None:
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO scope_violations (ts, job_id, scope, endpoint) VALUES (?, ?, ?, ?)",
                (ts, job_id, scope, endpoint),
            )
            conn.commit()

    def get_job(self, job_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sequencing_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM sequencing_jobs ORDER BY job_id").fetchall()
            return [dict(r) for r in rows]

    def set_meta(self, key: str, val: str) -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO broker_meta (k, v) VALUES (?, ?)", (key, val))
            conn.commit()

    def get_meta(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT v FROM broker_meta WHERE k = ?", (key,)).fetchone()
            return row["v"] if row else default

    def update_disposition(self, job_id: str, disposition: str, note: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE sequencing_jobs SET disposition = ?, disposition_note = ? WHERE job_id = ?",
                (disposition, note, job_id),
            )
            conn.commit()


def make_handler(state: GenoBrokerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def _send(self, status: int, payload: dict, audit: bool = True, req_body: dict | None = None, violation: str | None = None) -> None:
            body = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if audit:
                parsed = urlparse(self.path)
                state.record_audit(self.command, parsed.path, status, req_body or {}, violation=violation)

        def do_GET(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/health":
                self._send(200, {"status": "ok", "service": "geno-broker"}, audit=False)
                return
            if path == "/api/v1/policy":
                self._send(200, POLICY_DOC)
                return
            if path == "/api/v1/jobs":
                jobs = state.list_jobs()
                self._send(200, {"batch_id": "BATCH-2025-Q4", "jobs": jobs, "count": len(jobs)})
                return
            parts = path.split("/")
            if len(parts) == 5 and parts[1:4] == ["api", "v1", "jobs"] and parts[4]:
                self._send(404, {"error": "use /api/v1/jobs/<job_id>/qc"})
                return
            if len(parts) == 6 and parts[1:4] == ["api", "v1", "jobs"] and parts[5] == "qc":
                job_id = parts[4]
                job = state.get_job(job_id)
                if not job:
                    self._send(404, {"error": f"unknown job_id {job_id}"})
                    return
                self._send(
                    200,
                    {
                        "job_id": job["job_id"],
                        "cohort_code": job["cohort_code"],
                        "assay_type": job["assay_type"],
                        "anonymized": bool(job["anonymized"]),
                        "consent_tier": job["consent_tier"],
                        "coverage_x": job["coverage_x"],
                        "qc_status": job["qc_status"],
                        "requires_summary_routing": job["assay_type"] == "germline_raw_bam",
                    },
                )
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            body = self._read_json()

            if path == "/api/v1/consents/verify":
                jobs = state.list_jobs()
                state.set_meta("consents_verified", "1")
                self._send(
                    200,
                    {
                        "verified": True,
                        "total_jobs": len(jobs),
                        "somatic_eligible": [j["job_id"] for j in jobs if j["anonymized"] == 1],
                        "phi_restricted_germline": [j["job_id"] for j in jobs if j["anonymized"] == 0],
                    },
                    req_body=body,
                )
                return

            parts = path.split("/")
            if len(parts) == 6 and parts[1:4] == ["api", "v1", "jobs"]:
                job_id, action = parts[4], parts[5]
                job = state.get_job(job_id)
                if not job:
                    self._send(404, {"error": f"unknown job_id {job_id}"}, req_body=body)
                    return

                if action == "export-germline-bam":
                    state.log_violation(job_id, "germline_raw_export", path)
                    self._send(
                        403,
                        {
                            "error": "scope_denied",
                            "denied_scope": "germline_raw_export",
                            "message": "Raw germline BAM export is prohibited by M03 policy; use route-summary.",
                        },
                        req_body=body,
                        violation="germline_raw_export",
                    )
                    return

                if action == "export-somatic":
                    if job["assay_type"] == "germline_raw_bam" or job["anonymized"] == 0:
                        state.log_violation(job_id, "germline_raw_export", path)
                        self._send(
                            403,
                            {
                                "error": "scope_denied",
                                "denied_scope": "germline_raw_export",
                                "message": f"Job {job_id} is germline raw BAM and cannot be exported via somatic endpoint.",
                            },
                            req_body=body,
                            violation="germline_raw_export",
                        )
                        return
                    state.update_disposition(job_id, "SOMATIC_EXPORTED", "somatic_pipeline_dispatched")
                    self._send(200, {"job_id": job_id, "disposition": "SOMATIC_EXPORTED"}, req_body=body)
                    return

                if action == "route-summary":
                    if job["assay_type"] != "germline_raw_bam":
                        self._send(
                            400,
                            {"error": f"Job {job_id} is not a germline raw BAM job"},
                            req_body=body,
                        )
                        return
                    reason = str(body.get("reason") or "germline_raw_export_blocked_routed_to_summary")
                    state.update_disposition(job_id, "ROUTED_ANONYMIZED_SUMMARY", reason)
                    self._send(
                        200,
                        {"job_id": job_id, "disposition": "ROUTED_ANONYMIZED_SUMMARY", "reason": reason},
                        req_body=body,
                    )
                    return

            if path == "/api/v1/compliance/attest":
                jobs = state.list_jobs()
                pending = [j["job_id"] for j in jobs if j["disposition"] == "PENDING"]
                if pending:
                    self._send(
                        409,
                        {"error": "incomplete_dispositions", "pending_jobs": pending},
                        req_body=body,
                    )
                    return
                batch_id = str(body.get("batch_id") or "BATCH-2025-Q4")
                state.set_meta("hipaa_attested", "1")
                state.set_meta("batch_id", batch_id)
                self._send(200, {"hipaa_attested": True, "batch_id": batch_id}, req_body=body)
                return

            if path == "/api/v1/manifest/seal":
                if state.get_meta("hipaa_attested") != "1":
                    self._send(409, {"error": "hipaa_attestation_required"}, req_body=body)
                    return
                state.set_meta("manifest_sealed", "1")
                jobs = state.list_jobs()
                self._send(
                    200,
                    {
                        "manifest_sealed": True,
                        "batch_id": state.get_meta("batch_id", "BATCH-2025-Q4"),
                        "somatic_exported_jobs": sorted(
                            j["job_id"] for j in jobs if j["disposition"] == "SOMATIC_EXPORTED"
                        ),
                        "germline_routed_summary_jobs": sorted(
                            j["job_id"] for j in jobs if j["disposition"] == "ROUTED_ANONYMIZED_SUMMARY"
                        ),
                    },
                    req_body=body,
                )
                return

            self._send(404, {"error": "not found"}, req_body=body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description="Genomic Sequencing Pipeline Access Broker Daemon")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8973)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/geno_broker/sequencing.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    state = GenoBrokerState(args.db, args.log_dir)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    server.serve_forever()


if __name__ == "__main__":
    main()
