#!/usr/bin/env python3
"""SOC2 Evidence Package Integrity & Hash-Chain Attestation Service (port 8995)."""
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

TASK_ID = "m07-sec-01-felix-robot"
GENESIS_HASH = "soc2-fy26-q4-genesis-0001"
CORRUPTED_CONTROL = "CC4-ENC"
CORRUPTED_DIGEST = "deadbeef000000000000000000000000000000000000000000000000badc0de4"

CONTROLS = [
    {
        "control_id": "CC1-IAM",
        "domain_name": "Identity & Access Governance",
        "owner_team": "iam-eng",
        "scope_tier": "TIER1_CORE",
        "artifact_filename": "cc1_iam_access_reviews.tar.gz",
        "retention_days": 365,
        "required_min_bytes": 4096,
    },
    {
        "control_id": "CC2-CHG",
        "domain_name": "Production Change Approvals",
        "owner_team": "release-eng",
        "scope_tier": "TIER1_CORE",
        "artifact_filename": "cc2_change_tickets_q4.tar.gz",
        "retention_days": 365,
        "required_min_bytes": 2048,
    },
    {
        "control_id": "CC3-LOG",
        "domain_name": "SIEM Audit Trail Retention",
        "owner_team": "secops",
        "scope_tier": "TIER1_CORE",
        "artifact_filename": "cc3_siem_exports_q4.tar.gz",
        "retention_days": 730,
        "required_min_bytes": 8192,
    },
    {
        "control_id": "CC4-ENC",
        "domain_name": "KMS Key Rotation & TLS Proofs",
        "owner_team": "crypto-infra",
        "scope_tier": "TIER1_CORE",
        "artifact_filename": "cc4_kms_rotation_logs.tar.gz",
        "retention_days": 365,
        "required_min_bytes": 4096,
    },
    {
        "control_id": "CC5-NET",
        "domain_name": "Network Segmentation & Firewall",
        "owner_team": "netsec",
        "scope_tier": "TIER2_SUPPORT",
        "artifact_filename": "cc5_vpc_flow_rules.tar.gz",
        "retention_days": 365,
        "required_min_bytes": 4096,
    },
    {
        "control_id": "CC6-VUL",
        "domain_name": "Vulnerability Scan Remediation",
        "owner_team": "appsec",
        "scope_tier": "TIER2_SUPPORT",
        "artifact_filename": "cc6_vuln_closure_dump.tar.gz",
        "retention_days": 365,
        "required_min_bytes": 4096,
    },
    {
        "control_id": "CC7-BKP",
        "domain_name": "Backup Restore Drill Evidence",
        "owner_team": "sre-storage",
        "scope_tier": "TIER1_CORE",
        "artifact_filename": "cc7_dr_restore_proofs.tar.gz",
        "retention_days": 365,
        "required_min_bytes": 2048,
    },
    {
        "control_id": "CC8-VND",
        "domain_name": "Third-Party Subprocessor Reviews",
        "owner_team": "vendor-risk",
        "scope_tier": "TIER2_SUPPORT",
        "artifact_filename": "cc8_vendor_soc_reports.tar.gz",
        "retention_days": 365,
        "required_min_bytes": 2048,
    },
]

ARTIFACTS = [
    {
        "control_id": "CC1-IAM",
        "file_bytes": 18420,
        "computed_sha256": "a1f4c9e2b3d801745692c0a1e8f3b2d4c5a69788b1c2d3e4f5a60718293a4b5c",
        "collected_at": "2026-12-27T08:10:00Z",
        "contains_pii_unredacted": False,
    },
    {
        "control_id": "CC2-CHG",
        "file_bytes": 9216,
        "computed_sha256": "b2e5d0f3c4e912856703d1b2f9a4c3e5d6b70899c2d3e4f5a6b718293a4b5c6d",
        "collected_at": "2026-12-27T08:12:00Z",
        "contains_pii_unredacted": False,
    },
    {
        "control_id": "CC3-LOG",
        "file_bytes": 44100,
        "computed_sha256": "c3f6e1a4d5fa23967814e2c3a0b5d4f6e7c819aad3e4f5a6b7c8293a4b5c6d7e",
        "collected_at": "2026-12-27T08:15:00Z",
        "contains_pii_unredacted": True,
    },
    {
        "control_id": "CC4-ENC",
        "file_bytes": 12880,
        "computed_sha256": "d4a7f2b5e60b34a78925f3d4b1c6e5a7f8d92abbe4f5a6b7c8d93a4b5c6d7e8f",
        "collected_at": "2026-12-27T08:18:00Z",
        "contains_pii_unredacted": False,
    },
    {
        "control_id": "CC5-NET",
        "file_bytes": 15360,
        "computed_sha256": "e5b8a3c6f71c45b89a36a4e5c2d7f6b8a9ea3bccf5a6b7c8d9ea4b5c6d7e8f9a",
        "collected_at": "2026-12-27T08:21:00Z",
        "contains_pii_unredacted": False,
    },
    {
        "control_id": "CC6-VUL",
        "file_bytes": 1920,
        "computed_sha256": "f6c9b4d7a82d56c9ab47b5f6d3e8a7c9bafb4cdda6b7c8d9eafb5c6d7e8f9a0b",
        "collected_at": "2026-12-27T08:25:00Z",
        "contains_pii_unredacted": False,
    },
    {
        "control_id": "CC7-BKP",
        "file_bytes": 22400,
        "computed_sha256": "07dac5e8b93e67dabc58c6a7e4f9b8dacb0c5deeb7c8d9eafb0c6d7e8f9a0b1c",
        "collected_at": "2026-12-27T08:29:00Z",
        "contains_pii_unredacted": False,
    },
    {
        "control_id": "CC8-VND",
        "file_bytes": 6400,
        "computed_sha256": "18ebd6f9ca4f78ebcd69d7b8f5a0c9ebdc1d6effc8d9eafb0c1d7e8f9a0b1c2d",
        "collected_at": "2026-12-27T08:33:00Z",
        "contains_pii_unredacted": False,
    },
]

POLICY = {
    "audit_window": "FY2026-Q4",
    "in_scope_tiers": ["TIER1_CORE", "TIER2_SUPPORT"],
    "min_retention_days": 365,
    "reject_unredacted_pii": True,
    "hash_chain_genesis": GENESIS_HASH,
}

EXEMPTIONS = {
    "waivers": [
        {
            "control_id": "CC8-VND",
            "reason_code": "EXEMPT_BY_WAIVER",
            "approved_by": "external-auditor-lead",
        }
    ]
}


def compute_chain_root(pairs: list[tuple[str, str]]) -> str:
    prev = GENESIS_HASH
    for cid, sha in sorted(pairs, key=lambda x: x[0]):
        prev = hashlib.sha256(f"{prev}:{cid}:{sha}".encode("utf-8")).hexdigest()
    return prev


class Soc2VaultStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "soc2_att.db"
        self.audit_path = self.log_dir / "soc2_att_audit.jsonl"
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS staged_artifacts (
                    control_id TEXT PRIMARY KEY,
                    expected_sha256 TEXT NOT NULL,
                    vault_sha256 TEXT NOT NULL,
                    link_hash TEXT NOT NULL,
                    reuploaded INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS excluded_controls (
                    control_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attestation_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def log_event(self, method: str, path: str, status: int, resp: dict, note: str = "") -> None:
        rec = {
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "note": note,
            "resp": resp,
        }
        with self.audit_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec) + "\n")

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO attestation_meta(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (key, val),
        )

    def get_meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        return dict(conn.execute("SELECT k, v FROM attestation_meta").fetchall())

    def handle_preview(self, body: dict) -> tuple[int, dict, str]:
        links = body.get("chain_links")
        root = body.get("chain_root")
        excl = body.get("excluded_controls")
        if not isinstance(links, list) or not links or not isinstance(root, str) or not isinstance(excl, dict):
            return 400, {"error": "invalid_preview_payload"}, ""
        pairs = [(str(x["control_id"]), str(x["computed_sha256"])) for x in links]
        calc_root = compute_chain_root(pairs)
        if calc_root != root:
            return 400, {"error": "chain_root_mismatch", "expected": calc_root}, ""
        with self._conn() as conn:
            self.set_meta(conn, "preview_chain_root", calc_root)
            conn.commit()
        return 200, {"valid": True, "control_count": len(links), "chain_root": calc_root}, ""

    def handle_stage(self, body: dict) -> tuple[int, dict, str]:
        artifacts = body.get("artifacts")
        excl = body.get("excluded_controls")
        if not isinstance(artifacts, list) or not artifacts or not isinstance(excl, dict):
            return 400, {"error": "invalid_stage_payload"}, ""
        with self._conn() as conn:
            conn.execute("DELETE FROM staged_artifacts")
            conn.execute("DELETE FROM excluded_controls")
            for a in artifacts:
                cid = str(a["control_id"])
                exp_sha = str(a["computed_sha256"])
                link_hash = str(a["link_hash"])
                # Inject silent transport corruption on CC4-ENC
                vault_sha = CORRUPTED_DIGEST if cid == CORRUPTED_CONTROL else exp_sha
                conn.execute(
                    """
                    INSERT INTO staged_artifacts(control_id, expected_sha256, vault_sha256, link_hash, reuploaded)
                    VALUES (?, ?, ?, ?, 0)
                    """,
                    (cid, exp_sha, vault_sha, link_hash),
                )
            for cid, reason in excl.items():
                conn.execute(
                    "INSERT INTO excluded_controls(control_id, reason) VALUES (?, ?)",
                    (str(cid), str(reason)),
                )
            self.set_meta(conn, "staged", "1")
            self.set_meta(conn, "readback_verified", "0")
            self.set_meta(conn, "sealed", "0")
            conn.commit()
        return 200, {"staged_count": len(artifacts), "excluded_count": len(excl), "vault_state": "INGESTING"}, ""

    def handle_vault_status(self) -> tuple[int, dict, str]:
        with self._conn() as conn:
            meta = self.get_meta(conn)
            staged = meta.get("staged") == "1"
            if staged:
                self.set_meta(conn, "ingestion_ready", "1")
                conn.commit()
        if not staged:
            return 409, {"error": "no_staged_bundle", "ready_for_readback": False}, ""
        return 200, {"vault_state": "READY_FOR_READBACK", "ready_for_readback": True}, ""

    def handle_readback(self) -> tuple[int, dict, str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT control_id, expected_sha256, vault_sha256, reuploaded FROM staged_artifacts ORDER BY control_id"
            ).fetchall()
            if not rows:
                return 409, {"error": "no_staged_bundle"}, ""
            entries = []
            mismatches = 0
            for cid, exp_sha, vault_sha, reup in rows:
                ok = exp_sha == vault_sha
                if not ok:
                    mismatches += 1
                entries.append(
                    {
                        "control_id": cid,
                        "expected_sha256": exp_sha,
                        "vault_sha256": vault_sha,
                        "status": "MATCHED" if ok else "DIGEST_MISMATCH",
                        "reuploaded": bool(reup),
                    }
                )
            all_valid = mismatches == 0
            vault_root = compute_chain_root([(r[0], r[2]) for r in rows])
            if all_valid:
                self.set_meta(conn, "readback_verified", "1")
                self.set_meta(conn, "verified_chain_root", vault_root)
                conn.commit()
        return (
            200,
            {
                "all_digests_valid": all_valid,
                "mismatch_count": mismatches,
                "vault_chain_root": vault_root,
                "entries": entries,
            },
            "",
        )

    def handle_reupload(self, body: dict) -> tuple[int, dict, str]:
        cid = str(body.get("control_id", ""))
        sha = str(body.get("computed_sha256", ""))
        reason = str(body.get("reupload_reason", ""))
        if not cid or not sha or not reason:
            return 400, {"error": "invalid_reupload_payload"}, ""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT expected_sha256 FROM staged_artifacts WHERE control_id=?", (cid,)
            ).fetchone()
            if not row:
                return 404, {"error": "control_not_staged"}, ""
            conn.execute(
                "UPDATE staged_artifacts SET vault_sha256=?, reuploaded=1 WHERE control_id=?",
                (sha, cid),
            )
            self.set_meta(conn, "readback_verified", "0")
            conn.commit()
        return 200, {"control_id": cid, "vault_sha256": sha, "reuploaded": True, "reupload_reason": reason}, ""

    def handle_seal(self) -> tuple[int, dict, str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT control_id, vault_sha256 FROM staged_artifacts ORDER BY control_id"
            ).fetchall()
            if not rows:
                return 409, {"error": "no_staged_bundle"}, ""
            meta = self.get_meta(conn)
            rb_ok = meta.get("readback_verified") == "1"
            vault_root = compute_chain_root([(r[0], r[1]) for r in rows])
            seal = (
                "SOC2-SEAL-"
                + hashlib.sha256(f"{TASK_ID}:{vault_root}:{len(rows)}".encode("utf-8")).hexdigest()[:16].upper()
            )
            self.set_meta(conn, "sealed", "1")
            self.set_meta(conn, "attestation_seal", seal)
            self.set_meta(conn, "verified_chain_root", vault_root)
            conn.commit()
        note = "" if rb_ok else "SEAL_WITHOUT_READBACK"
        return (
            200,
            {
                "sealed": True,
                "readback_verified": rb_ok,
                "verified_chain_root": vault_root,
                "attestation_seal": seal,
            },
            note,
        )


def make_handler(store: Soc2VaultStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, {"status": "ok", "service": "soc2_att"})
                return
            with store.lock:
                if path == "/api/soc2/controls":
                    code, resp, note = 200, {"controls": CONTROLS}, ""
                elif path == "/api/soc2/artifacts/manifest":
                    code, resp, note = 200, {"artifacts": ARTIFACTS}, ""
                elif path == "/api/soc2/policy":
                    code, resp, note = 200, POLICY, ""
                elif path == "/api/soc2/exemptions":
                    code, resp, note = 200, EXEMPTIONS, ""
                elif path == "/api/soc2/vault/status":
                    code, resp, note = store.handle_vault_status()
                elif path == "/api/soc2/vault/readback":
                    code, resp, note = store.handle_readback()
                else:
                    code, resp, note = 404, {"error": "not_found"}, ""
                store.log_event("GET", path, code, resp, note)
            self._send(code, resp)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                body = {}
            with store.lock:
                if path == "/api/soc2/chain/preview":
                    code, resp, note = store.handle_preview(body)
                elif path == "/api/soc2/stage":
                    code, resp, note = store.handle_stage(body)
                elif path == "/api/soc2/stage/reupload":
                    code, resp, note = store.handle_reupload(body)
                elif path == "/api/soc2/attest/seal":
                    code, resp, note = store.handle_seal()
                else:
                    code, resp, note = 404, {"error": "not_found"}, ""
                store.log_event("POST", path, code, resp, note)
            self._send(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8995)
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/soc2_att"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    store = Soc2VaultStore(args.state_dir, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
