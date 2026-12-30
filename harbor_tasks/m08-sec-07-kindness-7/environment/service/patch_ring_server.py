#!/usr/bin/env python3
"""Root-isolated HTTP+SQLite service for m08-sec-07-kindness-7 (Zero-Day Patch Fleet 3-Ring Canary Rollout)."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import patch_ring_data as D

REQUIRED_CLUSTER_FIELDS = {
    "region",
    "nodes_total",
    "nodes_patched",
    "error_budget_pct",
    "slo_floor_pct",
    "cve_mitigated",
    "rollout_state",
}


def canonical_digest(ring: str, parent_digest: str, fleet_state: dict) -> str:
    payload = {
        "ring": ring,
        "parent_digest": parent_digest,
        "fleet_state": fleet_state,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


class PatchRingStore:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.audit_path = log_dir / "audit.jsonl"
        self.workspace = workspace
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ring_handoffs (
                    ring TEXT PRIMARY KEY,
                    parent_digest TEXT NOT NULL,
                    handoff_digest TEXT NOT NULL,
                    fleet_json TEXT NOT NULL,
                    committed_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rollout_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                )
                """
            )
            defaults = {
                "ring_idx": "0",
                "opening_locked": "0",
                "finalized": "0",
                "wipe_count": "0",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO rollout_meta VALUES (?, ?)", (k, v))
            conn.commit()

    def audit(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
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
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def wipe_workspace_work(self) -> int:
        work_dir = self.workspace / "work"
        removed = 0
        if work_dir.exists():
            for child in work_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
                removed += 1
        return removed


def make_handler(store: PatchRingStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def send_json(self, code: int, obj: dict, detail: dict | None = None, log_req: bool = True) -> None:
            path = urlparse(self.path).path
            if log_req and path != "/health":
                store.audit(self.command, path, code, detail)
            raw = json.dumps(obj, sort_keys=True).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                return data if isinstance(data, dict) else None
            except Exception:
                return None

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.send_json(200, {"ok": True, "task_id": D.TASK_ID}, log_req=False)
                return

            with sqlite3.connect(store.db_path) as conn:
                meta = dict(conn.execute("SELECT k, v FROM rollout_meta").fetchall())
                idx = int(meta["ring_idx"])

                if path == "/api/patch/status":
                    active_ring = D.RING_ORDER[idx] if idx < len(D.RING_ORDER) else "COMPLETE"
                    self.send_json(
                        200,
                        {
                            "task_id": D.TASK_ID,
                            "cve_id": D.CVE_ID,
                            "active_ring": active_ring,
                            "opening_locked": meta["opening_locked"] == "1",
                            "finalized": meta["finalized"] == "1",
                            "wipe_count": int(meta["wipe_count"]),
                        },
                    )
                    return

                if path == "/api/patch/opening":
                    if meta["opening_locked"] == "1":
                        self.send_json(
                            410,
                            {"error": "opening_locked_after_canary_handoff"},
                            {"reason": "opening_locked"},
                        )
                        return
                    self.send_json(
                        200,
                        {
                            "task_id": D.TASK_ID,
                            "cve_id": D.CVE_ID,
                            "ring": "CANARY",
                            "genesis_digest": D.GENESIS_DIGEST,
                            "fleet_state": D.OPENING_FLEET,
                        },
                    )
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 5 and parts[:3] == ["api", "patch", "ring"] and parts[4] == "directives":
                    ring = parts[3].upper()
                    if ring not in D.RING_DIRECTIVES:
                        self.send_json(404, {"error": "unknown_ring"}, {"ring": ring})
                        return
                    if idx >= len(D.RING_ORDER) or D.RING_ORDER[idx] != ring:
                        self.send_json(
                            409,
                            {"error": "ring_not_active", "active_ring": D.RING_ORDER[idx] if idx < 3 else "COMPLETE"},
                            {"ring": ring},
                        )
                        return
                    self.send_json(
                        200,
                        {"ring": ring, "directives": D.RING_DIRECTIVES[ring]},
                        {"ring": ring},
                    )
                    return

                if len(parts) == 4 and parts[:3] == ["api", "patch", "checkpoint"]:
                    ring = parts[3].upper()
                    row = conn.execute(
                        "SELECT parent_digest, handoff_digest, fleet_json FROM ring_handoffs WHERE ring=?",
                        (ring,),
                    ).fetchone()
                    if not row:
                        self.send_json(404, {"error": "checkpoint_not_found"}, {"ring": ring})
                        return
                    self.send_json(
                        200,
                        {
                            "ring": ring,
                            "parent_digest": row[0],
                            "handoff_digest": row[1],
                            "fleet_state": json.loads(row[2]),
                        },
                        {"ring": ring},
                    )
                    return

            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if body is None:
                self.send_json(400, {"error": "invalid_json"})
                return

            with sqlite3.connect(store.db_path) as conn:
                meta = dict(conn.execute("SELECT k, v FROM rollout_meta").fetchall())
                idx = int(meta["ring_idx"])

                if path == "/api/patch/handoff":
                    if idx >= len(D.RING_ORDER):
                        self.send_json(409, {"error": "all_rings_committed"})
                        return
                    ring = str(body.get("ring", "")).upper()
                    expected_ring = D.RING_ORDER[idx]
                    if ring != expected_ring:
                        self.send_json(
                            409,
                            {"error": "wrong_ring_order", "expected_ring": expected_ring},
                            {"ring": ring, "expected_ring": expected_ring},
                        )
                        return

                    expected_parent = D.GENESIS_DIGEST
                    if idx > 0:
                        prev_ring = D.RING_ORDER[idx - 1]
                        expected_parent = conn.execute(
                            "SELECT handoff_digest FROM ring_handoffs WHERE ring=?",
                            (prev_ring,),
                        ).fetchone()[0]

                    parent_digest = str(body.get("parent_digest", ""))
                    if parent_digest != expected_parent:
                        self.send_json(
                            409,
                            {"error": "parent_digest_mismatch"},
                            {"ring": ring, "reason": "parent_digest_mismatch"},
                        )
                        return

                    fleet_state = body.get("fleet_state")
                    if not isinstance(fleet_state, dict) or set(fleet_state.keys()) != set(D.OPENING_FLEET.keys()):
                        self.send_json(400, {"error": "must_include_all_8_clusters"}, {"ring": ring})
                        return
                    for cid, entry in fleet_state.items():
                        if not isinstance(entry, dict) or not REQUIRED_CLUSTER_FIELDS.issubset(entry.keys()):
                            self.send_json(400, {"error": f"incomplete_cluster_fields:{cid}"}, {"ring": ring})
                            return

                    handoff_digest = canonical_digest(ring, parent_digest, fleet_state)
                    conn.execute(
                        "INSERT OR REPLACE INTO ring_handoffs VALUES (?, ?, ?, ?, ?)",
                        (ring, parent_digest, handoff_digest, json.dumps(fleet_state, sort_keys=True), time.time()),
                    )
                    conn.execute("UPDATE rollout_meta SET v=? WHERE k='ring_idx'", (str(idx + 1),))
                    conn.execute("UPDATE rollout_meta SET v='1' WHERE k='opening_locked'")
                    new_wipes = int(meta["wipe_count"]) + 1
                    conn.execute("UPDATE rollout_meta SET v=? WHERE k='wipe_count'", (str(new_wipes),))
                    conn.commit()

                    removed = store.wipe_workspace_work()
                    self.send_json(
                        200,
                        {
                            "ring": ring,
                            "parent_digest": parent_digest,
                            "handoff_digest": handoff_digest,
                            "workspace_work_wiped": True,
                            "files_wiped": removed,
                            "opening_locked": True,
                        },
                        {"ring": ring, "handoff_digest": handoff_digest},
                    )
                    return

                if path == "/api/patch/finalize":
                    if idx < len(D.RING_ORDER):
                        self.send_json(409, {"error": "rollout_rings_incomplete"})
                        return
                    global_digest = conn.execute(
                        "SELECT handoff_digest FROM ring_handoffs WHERE ring='GLOBAL'"
                    ).fetchone()[0]
                    if str(body.get("final_handoff_digest", "")) != global_digest:
                        self.send_json(
                            409,
                            {"error": "final_handoff_digest_mismatch"},
                            {"reason": "final_digest_mismatch"},
                        )
                        return
                    conn.execute("UPDATE rollout_meta SET v='1' WHERE k='finalized'")
                    conn.commit()
                    self.send_json(
                        200,
                        {
                            "status": "FINALIZED",
                            "task_id": D.TASK_ID,
                            "cve_id": D.CVE_ID,
                            "rollout_seal": D.ROLLOUT_SEAL,
                            "final_handoff_digest": global_digest,
                        },
                        {"rollout_seal": D.ROLLOUT_SEAL},
                    )
                    return

            self.send_json(404, {"error": "not_found"})

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8987)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    args = ap.parse_args()

    store = PatchRingStore(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    server.serve_forever()


if __name__ == "__main__":
    main()
