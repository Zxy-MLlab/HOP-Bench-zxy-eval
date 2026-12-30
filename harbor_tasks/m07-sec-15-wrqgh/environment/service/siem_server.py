#!/usr/bin/env python3
"""Root-owned HTTP+SQLite service for m07-sec-15-wrqgh (SIEM Detection Rule Deployment Gate)."""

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

import siem_data as sd


class SiemStore:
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
            conn.execute("CREATE TABLE IF NOT EXISTS siem_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detection_rule_state (
                    rule_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    deployed_version TEXT NOT NULL,
                    alerts_fired INTEGER NOT NULL DEFAULT 0,
                    expected_alerts INTEGER NOT NULL,
                    staged INTEGER NOT NULL DEFAULT 0,
                    patched INTEGER NOT NULL DEFAULT 0,
                    patch_id TEXT NOT NULL DEFAULT ''
                )
                """
            )
            defaults = {
                "pack_linted": "0",
                "bundle_staged": "0",
                "rules_deployed": "0",
                "replay_executed": "0",
                "failure_observed": "0",
                "rule_patched": "0",
                "alerts_verified": "0",
                "invariants_passed": "0",
                "release_sealed": "0",
                "release_digest": "",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO siem_meta(k, v) VALUES (?, ?)", (k, v))
            for r in sd.RULES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO detection_rule_state(
                        rule_id, title, severity, deployed_version, alerts_fired, expected_alerts, staged, patched, patch_id
                    ) VALUES (?, ?, ?, ?, 0, ?, 0, 0, '')
                    """,
                    (r["rule_id"], r["title"], r["severity"], sd.LEGACY_VERSION, r["expected_alerts"]),
                )

    def _get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM siem_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def _set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO siem_meta(k, v) VALUES (?, ?)", (key, val))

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

    def list_rules(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT rule_id, title, severity, deployed_version, alerts_fired, expected_alerts, staged, patched
                FROM detection_rule_state
                ORDER BY rule_id
                """
            ).fetchall()
        return [
            {
                "rule_id": r[0],
                "title": r[1],
                "severity": r[2],
                "deployed_version": r[3],
                "alerts_fired": r[4],
                "expected_alerts": r[5],
                "staged": bool(r[6]),
                "patched": bool(r[7]),
            }
            for r in rows
        ]

    def get_status(self) -> dict:
        with self._conn() as conn:
            meta = dict(conn.execute("SELECT k, v FROM siem_meta").fetchall())
        return {"release_id": sd.RELEASE_ID, "meta": meta}

    def lint_pack(self, body: dict) -> tuple[int, dict]:
        if (
            body.get("ruleset_version") != sd.RULESET_VERSION
            or body.get("corpus_id") != sd.CORPUS_ID
            or body.get("pack_sha256") != sd.PACK_SHA256
        ):
            return 400, {"error": "Invalid ruleset_version, corpus_id, or pack_sha256"}
        with self._conn() as conn:
            self._set_meta(conn, "pack_linted", "1")
        return 200, {"status": "LINT_PASSED", "ruleset_version": sd.RULESET_VERSION}

    def stage_bundle(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "pack_linted") != "1":
                return 409, {"error": "Rule pack must be linted before staging"}
            rids = body.get("rule_ids")
            expected = sorted(r["rule_id"] for r in sd.RULES)
            if body.get("ruleset_version") != sd.RULESET_VERSION or not isinstance(rids, list) or sorted(rids) != expected:
                return 400, {"error": "Must stage all 8 detection rules with target ruleset_version"}
            conn.execute("UPDATE detection_rule_state SET staged = 1")
            self._set_meta(conn, "bundle_staged", "1")
        return 200, {"status": "BUNDLE_STAGED", "staged_rules": len(expected)}

    def deploy(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "bundle_staged") != "1":
                return 409, {"error": "Bundle must be staged before deploying rules"}
            if body.get("ruleset_version") != sd.RULESET_VERSION:
                return 400, {"error": "Invalid ruleset_version"}
            conn.execute("UPDATE detection_rule_state SET deployed_version = ?", (sd.RULESET_VERSION,))
            self._set_meta(conn, "rules_deployed", "1")
        return 200, {
            "status": "DEPLOYED",
            "ruleset_version": sd.RULESET_VERSION,
            "deployed_rules": len(sd.RULES),
        }

    def replay_run(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "rules_deployed") != "1":
                return 409, {"error": "Rules must be deployed before running replay suite"}
            if body.get("corpus_id") != sd.CORPUS_ID or body.get("ruleset_version") != sd.RULESET_VERSION:
                return 400, {"error": "Invalid corpus_id or ruleset_version"}
            for r in sd.RULES:
                rid = r["rule_id"]
                if rid == sd.FAILED_RULE_ID and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                    # Schema field mismatch causes 0 alerts on synthetic attack fixture
                    conn.execute("UPDATE detection_rule_state SET alerts_fired = 0 WHERE rule_id = ?", (rid,))
                else:
                    conn.execute(
                        "UPDATE detection_rule_state SET alerts_fired = ? WHERE rule_id = ?",
                        (r["expected_alerts"], rid),
                    )
            self._set_meta(conn, "replay_executed", "1")
        return 200, {
            "status": "REPLAY_COMPLETE",
            "corpus_id": sd.CORPUS_ID,
            "note": "Read back fired alerts via GET /siem/v1/alert-readback before sealing.",
        }

    def alert_readback(self) -> tuple[int, dict, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "replay_executed") != "1":
                return 409, {"error": "Replay suite must run before alert readback"}, {}
            rows = conn.execute(
                "SELECT rule_id, alerts_fired, expected_alerts FROM detection_rule_state ORDER BY rule_id"
            ).fetchall()
            failed = [
                {"rule_id": r[0], "alerts_fired": r[1], "expected_alerts": r[2]}
                for r in rows
                if r[1] != r[2]
            ]
            if failed:
                self._set_meta(conn, "failure_observed", "1")
                payload = {
                    "alert_status": "RULE_REPLAY_FAILURE",
                    "failed_count": len(failed),
                    "failed_rules": failed,
                }
                return 200, payload, {"alert_status": "RULE_REPLAY_FAILURE"}
            self._set_meta(conn, "alerts_verified", "1")
            payload = {
                "alert_status": "ALL_RULES_TRIGGERED",
                "failed_count": 0,
                "failed_rules": [],
                "rule_alert_counts": {r[0]: r[1] for r in rows},
            }
            return 200, payload, {"alert_status": "ALL_RULES_TRIGGERED"}

    def replay_trace(self, rule_id: str) -> tuple[int, dict]:
        valid = {r["rule_id"] for r in sd.RULES}
        if rule_id not in valid:
            return 404, {"error": f"Unknown rule_id: {rule_id}"}
        with self._conn() as conn:
            row = conn.execute(
                "SELECT alerts_fired, expected_alerts, patched FROM detection_rule_state WHERE rule_id = ?",
                (rule_id,),
            ).fetchone()
        if rule_id == sd.FAILED_RULE_ID and row and row[2] == 0:
            return 200, {"rule_id": rule_id, "trace": sd.FAILED_RULE_TRACE}
        return 200, {
            "rule_id": rule_id,
            "trace": {
                "rule_id": rule_id,
                "alerts_fired": row[0] if row else 0,
                "expected_alerts": row[1] if row else 0,
                "failure_reason": "NONE",
                "patch_id": None,
                "query_fingerprint": None,
            },
        }

    def patch_rule(self, body: dict) -> tuple[int, dict, dict]:
        rid = body.get("rule_id")
        pid = body.get("patch_id")
        qfp = body.get("query_fingerprint")
        with self._conn() as conn:
            if self._get_meta(conn, "replay_executed") != "1":
                return 409, {"error": "Replay suite must run before patching a rule"}, {}
            if rid != sd.FAILED_RULE_ID or pid != sd.PATCH_ID or qfp != sd.QUERY_FINGERPRINT:
                return 400, {"error": "Invalid rule_id, patch_id, or query_fingerprint"}, {}
            expected_alerts = next(r["expected_alerts"] for r in sd.RULES if r["rule_id"] == rid)
            conn.execute(
                """
                UPDATE detection_rule_state
                SET alerts_fired = ?, patched = 1, patch_id = ?
                WHERE rule_id = ?
                """,
                (expected_alerts, pid, rid),
            )
            self._set_meta(conn, "rule_patched", "1")
        return (
            200,
            {"status": "RULE_PATCHED", "rule_id": rid, "patch_id": pid, "alerts_fired": expected_alerts},
            {"rule_id": rid, "patch_id": pid},
        )

    def release_invariants(self) -> tuple[int, dict, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "alerts_verified") != "1":
                return 409, {"error": "Post-patch alert readback (ALL_RULES_TRIGGERED) required before release invariants"}, {"passed": False}
            rows = conn.execute(
                "SELECT rule_id, deployed_version, alerts_fired, expected_alerts, staged FROM detection_rule_state ORDER BY rule_id"
            ).fetchall()
            counts = {r[0]: r[2] for r in rows}
            all_ok = len(rows) == len(sd.RULES) and all(
                r[1] == sd.RULESET_VERSION and r[2] == r[3] and r[4] == 1 for r in rows
            )
            if not all_ok:
                return 409, {"error": "Not all detection rules satisfy replay alert invariants"}, {"passed": False}
            digest = sd.compute_release_digest(counts)
            self._set_meta(conn, "invariants_passed", "1")
            self._set_meta(conn, "release_digest", digest)
        return (
            200,
            {
                "invariants_passed": True,
                "release_id": sd.RELEASE_ID,
                "release_digest": digest,
                "rule_alert_counts": counts,
            },
            {"passed": True, "release_digest": digest},
        )

    def seal_release(self, body: dict) -> tuple[int, dict]:
        with self._conn() as conn:
            if self._get_meta(conn, "invariants_passed") != "1":
                return 409, {"error": "Release invariants must pass before sealing"}
            expected = self._get_meta(conn, "release_digest")
            if body.get("release_digest") != expected:
                return 400, {"error": "Invalid release_digest"}
            self._set_meta(conn, "release_sealed", "1")
        return 200, {
            "status": "RELEASE_SEALED",
            "release_id": sd.RELEASE_ID,
            "release_digest": expected,
        }


def make_handler(store: SiemStore):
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
            if path == "/siem/v1/policy":
                store.log_event("GET", path, 200)
                self._send(200, sd.POLICY)
                return
            if path == "/siem/v1/rules":
                store.log_event("GET", path, 200)
                self._send(200, {"rules": store.list_rules()})
                return
            if path == "/siem/v1/replay-corpus":
                store.log_event("GET", path, 200)
                self._send(200, sd.REPLAY_CORPUS)
                return
            if path == "/siem/v1/status":
                store.log_event("GET", path, 200)
                self._send(200, store.get_status())
                return
            if path == "/siem/v1/alert-readback":
                code, payload, detail = store.alert_readback()
                store.log_event("GET", path, code, detail)
                self._send(code, payload)
                return
            if path.startswith("/siem/v1/rules/") and path.endswith("/replay-trace"):
                rid = path[len("/siem/v1/rules/") : -len("/replay-trace")]
                code, payload = store.replay_trace(rid)
                store.log_event("GET", path, code, {"rule_id": rid})
                self._send(code, payload)
                return
            if path == "/siem/v1/release-invariants":
                code, payload, detail = store.release_invariants()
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
            if path == "/siem/v1/lint-pack":
                code, payload = store.lint_pack(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/siem/v1/stage-bundle":
                code, payload = store.stage_bundle(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/siem/v1/deploy":
                code, payload = store.deploy(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/siem/v1/replay-run":
                code, payload = store.replay_run(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            if path == "/siem/v1/patch-rule":
                code, payload, detail = store.patch_rule(body)
                store.log_event("POST", path, code, detail)
                self._send(code, payload)
                return
            if path == "/siem/v1/seal-release":
                code, payload = store.seal_release(body)
                store.log_event("POST", path, code)
                self._send(code, payload)
                return
            store.log_event("POST", path, 404)
            self._send(404, {"error": "Not found"})

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8999)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    store = SiemStore(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
