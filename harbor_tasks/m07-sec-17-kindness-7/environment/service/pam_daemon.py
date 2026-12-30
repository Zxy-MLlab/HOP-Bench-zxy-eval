#!/usr/bin/env python3
"""Root-owned PAM certification daemon for m07-sec-17-kindness-7."""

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

import pam_data as pd


class PamStore:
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
            conn.execute("CREATE TABLE IF NOT EXISTS pam_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS role_cert_state (
                    role_id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    initial_stale_grants INTEGER NOT NULL,
                    remaining_stale_grants INTEGER NOT NULL,
                    lingering_sessions INTEGER NOT NULL DEFAULT 0,
                    batched INTEGER NOT NULL DEFAULT 0,
                    session_terminated INTEGER NOT NULL DEFAULT 0,
                    kill_auth_code TEXT NOT NULL DEFAULT ''
                )
                """
            )
            defaults = {
                "snapshot_verified": "0",
                "batch_built": "0",
                "revoked": "0",
                "lingering_observed": "0",
                "session_terminated": "0",
                "directory_clean_verified": "0",
                "tokens_invalidated": "0",
                "owners_attested": "0",
                "cert_gate_passed": "0",
                "certified": "0",
                "cert_digest": "",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO pam_meta(k, v) VALUES (?, ?)", (k, v))
            for r in pd.ROLES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO role_cert_state(
                        role_id, owner, initial_stale_grants, remaining_stale_grants,
                        lingering_sessions, batched, session_terminated, kill_auth_code
                    ) VALUES (?, ?, ?, ?, 0, 0, 0, '')
                    """,
                    (r["role_id"], r["owner"], r["stale_grants"], r["stale_grants"]),
                )

    def _get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM pam_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def _set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO pam_meta(k, v) VALUES (?, ?)", (key, val))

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

    def list_roles(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT role_id, owner, initial_stale_grants, remaining_stale_grants,
                       lingering_sessions, batched, session_terminated
                FROM role_cert_state
                ORDER BY role_id
                """
            ).fetchall()
        return [
            {
                "role_id": r[0],
                "owner": r[1],
                "initial_stale_grants": r[2],
                "remaining_stale_grants": r[3],
                "lingering_sessions": r[4],
                "batched": bool(r[5]),
                "session_terminated": bool(r[6]),
            }
            for r in rows
        ]

    def get_status(self) -> dict:
        with self._conn() as conn:
            meta = dict(conn.execute("SELECT k, v FROM pam_meta").fetchall())
        return {"campaign_id": pd.CAMPAIGN_ID, "meta": meta}

    def verify_snapshot(self, body: dict) -> tuple[int, dict]:
        if (
            body.get("campaign_id") != pd.CAMPAIGN_ID
            or body.get("policy_baseline") != pd.POLICY_BASELINE
            or body.get("directory_snapshot_sha256") != pd.DIRECTORY_SNAPSHOT_SHA256
        ):
            return 400, {"error": "Invalid campaign_id, policy_baseline, or directory_snapshot_sha256"}
        with self._conn() as conn:
            self._set_meta(conn, "snapshot_verified", "1")
        return 200, {"status": "SNAPSHOT_VERIFIED", "campaign_id": pd.CAMPAIGN_ID}

    def build_batch(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "snapshot_verified") != "1":
                return 409, {"error": "Directory snapshot must be verified before building revocation batch"}
            rids = body.get("role_ids")
            expected = sorted(r["role_id"] for r in pd.ROLES)
            if body.get("campaign_id") != pd.CAMPAIGN_ID or not isinstance(rids, list) or sorted(rids) != expected:
                return 400, {"error": "Batch must include campaign_id and all 8 privileged roles"}
            conn.execute("UPDATE role_cert_state SET batched = 1")
            self._set_meta(conn, "batch_built", "1")
        return 200, {"status": "BATCH_BUILT", "batched_roles": len(expected)}

    def revoke(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "batch_built") != "1":
                return 409, {"error": "Revocation batch must be built before revoking grants"}
            if body.get("campaign_id") != pd.CAMPAIGN_ID:
                return 400, {"error": "Invalid campaign_id"}
            conn.execute("UPDATE role_cert_state SET remaining_stale_grants = 0")
            if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                # Simulate a cached OIDC elevated session surviving group revocation on ROLE-CI-PROD-DEPLOYER
                conn.execute(
                    "UPDATE role_cert_state SET lingering_sessions = 1 WHERE role_id = ?",
                    (pd.LINGERING_ROLE_ID,),
                )
            self._set_meta(conn, "revoked", "1")
        return 200, {
            "status": "GRANTS_REVOKED",
            "campaign_id": pd.CAMPAIGN_ID,
            "revoked_roles": len(pd.ROLES),
            "note": "Run directory-readback to verify zero lingering elevated sessions before certification.",
        }

    def directory_readback(self) -> tuple[int, dict, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "revoked") != "1":
                return 409, {"error": "Stale grants must be revoked before directory readback"}, {}
            rows = conn.execute(
                "SELECT role_id, remaining_stale_grants, lingering_sessions FROM role_cert_state ORDER BY role_id"
            ).fetchall()
            lingering = [
                {"role_id": r[0], "remaining_stale_grants": r[1], "lingering_sessions": r[2]}
                for r in rows
                if r[1] > 0 or r[2] > 0
            ]
            if lingering:
                self._set_meta(conn, "lingering_observed", "1")
                payload = {
                    "directory_status": "LINGERING_SESSION_FOUND",
                    "flagged_count": len(lingering),
                    "flagged_roles": lingering,
                }
                return 200, payload, {"directory_status": "LINGERING_SESSION_FOUND"}
            self._set_meta(conn, "directory_clean_verified", "1")
            payload = {
                "directory_status": "DIRECTORY_CLEAN",
                "flagged_count": 0,
                "flagged_roles": [],
            }
            return 200, payload, {"directory_status": "DIRECTORY_CLEAN"}

    def role_sessions(self, role_id: str) -> tuple[int, dict]:
        valid = {r["role_id"] for r in pd.ROLES}
        if role_id not in valid:
            return 404, {"error": f"Unknown role_id: {role_id}"}
        with self._conn() as conn:
            row = conn.execute(
                "SELECT lingering_sessions, session_terminated FROM role_cert_state WHERE role_id = ?",
                (role_id,),
            ).fetchone()
        if role_id == pd.LINGERING_ROLE_ID and row and row[0] > 0 and row[1] == 0:
            return 200, {"role_id": role_id, "active_sessions": [pd.LINGERING_SESSION_DETAIL]}
        return 200, {"role_id": role_id, "active_sessions": []}

    def terminate_session(self, body: dict) -> tuple[int, dict, dict]:
        rid = body.get("role_id")
        sid = body.get("session_id")
        code = body.get("kill_auth_code")
        with self._conn() as conn:
            if self._get_meta(conn, "revoked") != "1":
                return 409, {"error": "Revocation must execute before terminating lingering sessions"}, {}
            if rid != pd.LINGERING_ROLE_ID or sid != pd.LINGERING_SESSION_ID or code != pd.KILL_AUTH_CODE:
                return 400, {"error": "Invalid role_id, session_id, or kill_auth_code"}, {}
            conn.execute(
                """
                UPDATE role_cert_state
                SET lingering_sessions = 0, session_terminated = 1, kill_auth_code = ?
                WHERE role_id = ?
                """,
                (code, rid),
            )
            self._set_meta(conn, "session_terminated", "1")
        return (
            200,
            {"status": "SESSION_TERMINATED", "role_id": rid, "session_id": sid},
            {"role_id": rid, "session_id": sid, "kill_auth_code": code},
        )

    def verify_tokens(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "directory_clean_verified") != "1":
                return 409, {"error": "Clean directory-readback required before verifying token invalidation"}
            if body.get("campaign_id") != pd.CAMPAIGN_ID:
                return 400, {"error": "Invalid campaign_id"}
            self._set_meta(conn, "tokens_invalidated", "1")
        return 200, {"status": "TOKENS_INVALIDATED", "campaign_id": pd.CAMPAIGN_ID}

    def attest_owners(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "tokens_invalidated") != "1":
                return 409, {"error": "Token invalidation must be verified before recording owner attestations"}
            if body.get("campaign_id") != pd.CAMPAIGN_ID:
                return 400, {"error": "Invalid campaign_id"}
            self._set_meta(conn, "owners_attested", "1")
        return 200, {"status": "OWNERS_ATTESTED", "attested_roles": len(pd.ROLES)}

    def cert_gate(self) -> tuple[int, dict, dict]:
        with self._conn() as conn:
            if (
                self._get_meta(conn, "directory_clean_verified") != "1"
                or self._get_meta(conn, "tokens_invalidated") != "1"
                or self._get_meta(conn, "owners_attested") != "1"
            ):
                return (
                    409,
                    {"error": "Certification gate requires DIRECTORY_CLEAN readback, token invalidation, and owner attestation"},
                    {"passed": False},
                )
            rows = conn.execute(
                """
                SELECT role_id, initial_stale_grants, remaining_stale_grants, lingering_sessions, batched
                FROM role_cert_state
                ORDER BY role_id
                """
            ).fetchall()
            revoked_counts = {r[0]: int(r[1]) for r in rows}
            all_clean = len(rows) == len(pd.ROLES) and all(r[2] == 0 and r[3] == 0 and r[4] == 1 for r in rows)
            if not all_clean:
                return 409, {"error": "One or more roles still have stale grants or lingering sessions"}, {"passed": False}
            digest = pd.compute_cert_digest(revoked_counts)
            self._set_meta(conn, "cert_gate_passed", "1")
            self._set_meta(conn, "cert_digest", digest)
        return (
            200,
            {
                "gate_passed": True,
                "campaign_id": pd.CAMPAIGN_ID,
                "cert_digest": digest,
                "role_revoked_counts": revoked_counts,
            },
            {"passed": True, "cert_digest": digest},
        )

    def seal(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "cert_gate_passed") != "1":
                return 409, {"error": "Certification gate must pass before sealing"}
            expected = self._get_meta(conn, "cert_digest")
            if body.get("cert_digest") != expected:
                return 400, {"error": "Invalid cert_digest"}
            self._set_meta(conn, "certified", "1")
        return 200, {
            "status": "CERTIFIED",
            "campaign_id": pd.CAMPAIGN_ID,
            "cert_digest": expected,
        }


def make_handler(store: PamStore):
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
            if path == "/pam/v1/brief":
                store.log_event("GET", path, 200)
                self._send(200, pd.BRIEF)
                return
            if path == "/pam/v1/roles":
                store.log_event("GET", path, 200)
                self._send(200, {"roles": store.list_roles()})
                return
            if path == "/pam/v1/stale-grants":
                store.log_event("GET", path, 200)
                self._send(200, pd.STALE_GRANTS_ROSTER)
                return
            if path == "/pam/v1/status":
                store.log_event("GET", path, 200)
                self._send(200, store.get_status())
                return
            if path == "/pam/v1/directory-readback":
                code, payload, detail = store.directory_readback()
                store.log_event("GET", path, code, detail)
                self._send(code, payload)
                return
            if path.startswith("/pam/v1/roles/") and path.endswith("/sessions"):
                rid = path[len("/pam/v1/roles/") : -len("/sessions")]
                code, payload = store.role_sessions(rid)
                store.log_event("GET", path, code, {"role_id": rid})
                self._send(code, payload)
                return
            if path == "/pam/v1/cert-gate":
                code, payload, detail = store.cert_gate()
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
            if path == "/pam/v1/verify-snapshot":
                code, payload = store.verify_snapshot(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/pam/v1/build-batch":
                code, payload = store.build_batch(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/pam/v1/revoke":
                code, payload = store.revoke(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/pam/v1/terminate-session":
                code, payload, detail = store.terminate_session(body)
                store.log_event("POST", path, code, detail)
                self._send(code, payload)
                return
            if path == "/pam/v1/verify-tokens":
                code, payload = store.verify_tokens(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/pam/v1/attest-owners":
                code, payload = store.attest_owners(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/pam/v1/seal":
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
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    store = PamStore(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
