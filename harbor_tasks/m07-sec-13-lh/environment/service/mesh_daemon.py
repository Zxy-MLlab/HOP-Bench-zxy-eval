#!/usr/bin/env python3
"""Root-owned control-plane daemon for m07-sec-13-lh (Zero-Trust mTLS Mesh Policy Publish)."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import mesh_data as md


class MeshStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS mesh_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS namespace_policy_state (
                    namespace_id TEXT PRIMARY KEY,
                    cluster TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    active_revision TEXT NOT NULL,
                    mtls_mode TEXT NOT NULL,
                    planned INTEGER NOT NULL DEFAULT 0,
                    resynced INTEGER NOT NULL DEFAULT 0,
                    resync_token TEXT NOT NULL DEFAULT ''
                )
                """
            )
            defaults = {
                "trust_validated": "0",
                "plan_compiled": "0",
                "policy_applied": "0",
                "drift_detected_once": "0",
                "drift_resynced": "0",
                "drift_clean_verified": "0",
                "handshakes_verified": "0",
                "signoff_gate_passed": "0",
                "sealed": "0",
                "attestation_hash": "",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO mesh_meta(k, v) VALUES (?, ?)", (k, v))
            for ns in md.NAMESPACES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO namespace_policy_state(
                        namespace_id, cluster, tier, active_revision, mtls_mode, planned, resynced, resync_token
                    ) VALUES (?, ?, ?, ?, 'PERMISSIVE', 0, 0, '')
                    """,
                    (ns["namespace_id"], ns["cluster"], ns["tier"], md.LEGACY_REVISION),
                )

    def _get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM mesh_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def _set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO mesh_meta(k, v) VALUES (?, ?)", (key, val))

    def log_event(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
        with self.lock:
            self.seq += 1
            rec = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "detail": detail or {},
            }
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def list_namespaces(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT namespace_id, cluster, tier, active_revision, mtls_mode, planned, resynced
                FROM namespace_policy_state
                ORDER BY namespace_id
                """
            ).fetchall()
        return [
            {
                "namespace_id": r[0],
                "cluster": r[1],
                "tier": r[2],
                "active_revision": r[3],
                "mtls_mode": r[4],
                "planned": bool(r[5]),
                "resynced": bool(r[6]),
            }
            for r in rows
        ]

    def get_status(self) -> dict:
        with self._conn() as conn:
            meta = dict(conn.execute("SELECT k, v FROM mesh_meta").fetchall())
        return {"change_request": md.CHANGE_REQUEST, "meta": meta}

    def validate_trust(self, body: dict) -> tuple[int, dict]:
        if (
            body.get("policy_revision") != md.TARGET_REVISION
            or body.get("trust_domain") != md.TRUST_DOMAIN
            or body.get("policy_sha256") != md.POLICY_SHA256
        ):
            return 400, {"error": "Policy revision, SPIFFE trust domain, or SHA-256 digest mismatch"}
        with self._conn() as conn:
            self._set_meta(conn, "trust_validated", "1")
        return 200, {"status": "TRUST_VALIDATED", "trust_domain": md.TRUST_DOMAIN, "policy_revision": md.TARGET_REVISION}

    def compile_plan(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "trust_validated") != "1":
                return 409, {"error": "SPIFFE trust validation must complete before compiling mesh plan"}
            ns_ids = body.get("namespace_ids")
            expected = sorted(n["namespace_id"] for n in md.NAMESPACES)
            if body.get("policy_revision") != md.TARGET_REVISION or not isinstance(ns_ids, list) or sorted(ns_ids) != expected:
                return 400, {"error": "Plan must include target policy_revision and all 8 service-mesh namespaces"}
            conn.execute("UPDATE namespace_policy_state SET planned = 1")
            self._set_meta(conn, "plan_compiled", "1")
        return 200, {"status": "PLAN_COMPILED", "planned_namespaces": len(expected)}

    def apply_policy(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "plan_compiled") != "1":
                return 409, {"error": "Mesh publish plan must be compiled before applying policy"}
            if body.get("policy_revision") != md.TARGET_REVISION:
                return 400, {"error": "Invalid policy_revision"}
            for ns in md.NAMESPACES:
                nid = ns["namespace_id"]
                if nid == md.DRIFTED_NAMESPACE and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                    # Simulate xDS ACK stall leaving ns-kyc-ingest on legacy permissive revision
                    conn.execute(
                        "UPDATE namespace_policy_state SET active_revision = ?, mtls_mode = 'PERMISSIVE' WHERE namespace_id = ?",
                        (md.LEGACY_REVISION, nid),
                    )
                else:
                    conn.execute(
                        "UPDATE namespace_policy_state SET active_revision = ?, mtls_mode = 'STRICT' WHERE namespace_id = ?",
                        (md.TARGET_REVISION, nid),
                    )
            self._set_meta(conn, "policy_applied", "1")
        return 200, {
            "status": "APPLIED",
            "policy_revision": md.TARGET_REVISION,
            "submitted_namespaces": len(md.NAMESPACES),
            "note": "Run drift-readback to verify Envoy sidecar convergence before signoff.",
        }

    def drift_readback(self) -> tuple[int, dict, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "policy_applied") != "1":
                return 409, {"error": "Policy must be applied before drift readback"}, {}
            rows = conn.execute(
                "SELECT namespace_id, cluster, active_revision, mtls_mode FROM namespace_policy_state ORDER BY namespace_id"
            ).fetchall()
            drifted = [
                {"namespace_id": r[0], "cluster": r[1], "active_revision": r[2], "mtls_mode": r[3]}
                for r in rows
                if r[2] != md.TARGET_REVISION or r[3] != "STRICT"
            ]
            if drifted:
                self._set_meta(conn, "drift_detected_once", "1")
                payload = {
                    "drift_status": "DRIFT_DETECTED",
                    "expected_revision": md.TARGET_REVISION,
                    "drifted_count": len(drifted),
                    "drifted_namespaces": drifted,
                }
                return 200, payload, {"drift_status": "DRIFT_DETECTED"}
            self._set_meta(conn, "drift_clean_verified", "1")
            payload = {
                "drift_status": "ZERO_DRIFT",
                "expected_revision": md.TARGET_REVISION,
                "drifted_count": 0,
                "drifted_namespaces": [],
            }
            return 200, payload, {"drift_status": "ZERO_DRIFT"}

    def sidecar_diag(self, ns_id: str) -> tuple[int, dict]:
        valid = {n["namespace_id"] for n in md.NAMESPACES}
        if ns_id not in valid:
            return 404, {"error": f"Unknown namespace: {ns_id}"}
        with self._conn() as conn:
            row = conn.execute(
                "SELECT active_revision, mtls_mode, resynced FROM namespace_policy_state WHERE namespace_id = ?",
                (ns_id,),
            ).fetchone()
        if ns_id == md.DRIFTED_NAMESPACE and row and row[2] == 0:
            return 200, {"namespace_id": ns_id, "diagnostic": md.SIDECAR_DIAG}
        return 200, {
            "namespace_id": ns_id,
            "diagnostic": {
                "namespace_id": ns_id,
                "active_revision": row[0] if row else md.LEGACY_REVISION,
                "mtls_mode": row[1] if row else "PERMISSIVE",
                "root_cause": "NONE",
                "resync_token": None,
            },
        }

    def resync_namespace(self, body: dict) -> tuple[int, dict, dict]:
        ns_id = body.get("namespace_id")
        rev = body.get("policy_revision")
        token = body.get("resync_token")
        with self._conn() as conn:
            if self._get_meta(conn, "policy_applied") != "1":
                return 409, {"error": "Policy must be applied before resync"}, {}
            if ns_id != md.DRIFTED_NAMESPACE or rev != md.TARGET_REVISION or token != md.RESYNC_TOKEN:
                return 400, {"error": "Invalid namespace_id, policy_revision, or resync_token"}, {}
            conn.execute(
                """
                UPDATE namespace_policy_state
                SET active_revision = ?, mtls_mode = 'STRICT', resynced = 1, resync_token = ?
                WHERE namespace_id = ?
                """,
                (md.TARGET_REVISION, token, ns_id),
            )
            self._set_meta(conn, "drift_resynced", "1")
        return (
            200,
            {"status": "RESYNCED", "namespace_id": ns_id, "active_revision": rev, "mtls_mode": "STRICT"},
            {"namespace_id": ns_id, "resync_token": token},
        )

    def handshake_check(self) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "drift_clean_verified") != "1":
                return 409, {"error": "Clean drift readback (ZERO_DRIFT) required before mTLS handshake check"}
            rows = conn.execute(
                "SELECT namespace_id, active_revision, mtls_mode FROM namespace_policy_state ORDER BY namespace_id"
            ).fetchall()
            if any(r[1] != md.TARGET_REVISION or r[2] != "STRICT" for r in rows):
                return 409, {"error": "One or more namespaces failed strict mTLS handshake probe"}
            self._set_meta(conn, "handshakes_verified", "1")
        return 200, {
            "status": "HANDSHAKES_VERIFIED",
            "verified_namespaces": len(rows),
            "cipher_suite_profile": md.CIPHER_SUITE_PROFILE,
        }

    def signoff_gate(self) -> tuple[int, dict, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "drift_clean_verified") != "1" or self._get_meta(conn, "handshakes_verified") != "1":
                return 409, {"error": "Cannot pass signoff-gate before clean drift readback and mTLS handshake check"}, {"passed": False}
            rows = conn.execute(
                "SELECT namespace_id, active_revision, mtls_mode, planned FROM namespace_policy_state ORDER BY namespace_id"
            ).fetchall()
            ns_revisions = {r[0]: r[1] for r in rows}
            all_strict = len(rows) == len(md.NAMESPACES) and all(
                r[1] == md.TARGET_REVISION and r[2] == "STRICT" and r[3] == 1 for r in rows
            )
            if not all_strict:
                return 409, {"error": "Not all namespaces are strictly converged"}, {"passed": False}
            att_hash = md.compute_attestation_hash(ns_revisions)
            self._set_meta(conn, "signoff_gate_passed", "1")
            self._set_meta(conn, "attestation_hash", att_hash)
        return (
            200,
            {
                "gate_passed": True,
                "change_request": md.CHANGE_REQUEST,
                "attestation_hash": att_hash,
                "namespace_revisions": ns_revisions,
            },
            {"passed": True, "attestation_hash": att_hash},
        )

    def seal(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "signoff_gate_passed") != "1":
                return 409, {"error": "Signoff gate must pass before sealing mesh publish"}
            expected = self._get_meta(conn, "attestation_hash")
            if body.get("attestation_hash") != expected:
                return 400, {"error": "Invalid attestation_hash"}
            self._set_meta(conn, "sealed", "1")
        return 200, {
            "status": "SEALED",
            "change_request": md.CHANGE_REQUEST,
            "attestation_hash": expected,
        }


def make_handler(store: MeshStore):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def log_message(self, fmt: str, *args) -> None:
            return

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, {"ok": True})
                return
            if path == "/api/mesh/charter":
                store.log_event("GET", path, 200)
                self._send(200, md.CHARTER)
                return
            if path == "/api/mesh/namespaces":
                store.log_event("GET", path, 200)
                self._send(200, {"namespaces": store.list_namespaces()})
                return
            if path == "/api/mesh/policy-bundle":
                store.log_event("GET", path, 200)
                self._send(200, md.POLICY_BUNDLE)
                return
            if path == "/api/mesh/status":
                store.log_event("GET", path, 200)
                self._send(200, store.get_status())
                return
            if path == "/api/mesh/drift-readback":
                code, payload, detail = store.drift_readback()
                store.log_event("GET", path, code, detail)
                self._send(code, payload)
                return
            if path.startswith("/api/mesh/namespaces/") and path.endswith("/sidecar-diag"):
                ns_id = path[len("/api/mesh/namespaces/") : -len("/sidecar-diag")]
                code, payload = store.sidecar_diag(ns_id)
                store.log_event("GET", path, code, {"namespace_id": ns_id})
                self._send(code, payload)
                return
            if path == "/api/mesh/signoff-gate":
                code, payload, detail = store.signoff_gate()
                store.log_event("GET", path, code, detail)
                self._send(code, payload)
                return
            store.log_event("GET", path, 404)
            self._send(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                store.log_event("POST", path, 400)
                self._send(400, {"error": "Invalid JSON body"})
                return
            if path == "/api/mesh/validate-trust":
                code, payload = store.validate_trust(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/api/mesh/compile-plan":
                code, payload = store.compile_plan(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/api/mesh/apply":
                code, payload = store.apply_policy(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/api/mesh/resync":
                code, payload, detail = store.resync_namespace(body)
                store.log_event("POST", path, code, detail)
                self._send(code, payload)
                return
            if path == "/api/mesh/handshake-check":
                code, payload = store.handshake_check()
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/api/mesh/seal":
                code, payload = store.seal(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            store.log_event("POST", path, 404)
            self._send(404, {"error": "Not found"})

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8998)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    store = MeshStore(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
