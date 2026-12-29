#!/usr/bin/env python3
"""HTTP + SQLite service for Oncology Chemotherapy Infusion 3-Cycle Continuity (m08-med-09-kindness-7)."""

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

from chemo_data import CYCLE_LABS, CYCLE_ORDER, GENESIS_DIGEST, OPENING_PATIENTS

DB_LOCK = threading.Lock()


def canonical_digest(cycle: str, parent_digest: str, patients: dict) -> str:
    payload = {
        "cycle": cycle,
        "parent_digest": parent_digest,
        "patients": patients,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chemo_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cycle_checkpoints (
                cycle TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                handoff_digest TEXT NOT NULL,
                patients_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO chemo_meta (k, v) VALUES ('opening_locked', '0')")
        conn.execute("INSERT OR IGNORE INTO chemo_meta (k, v) VALUES ('sealed', '0')")
        conn.execute("INSERT OR IGNORE INTO chemo_meta (k, v) VALUES ('wipe_count', '0')")
        conn.commit()


def wipe_workspace_work(workspace: Path) -> int:
    work_dir = workspace / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    removed = 0
    for child in list(work_dir.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
        removed += 1
    return removed


class ChemoRegistryState:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.log_dir = log_dir
        self.workspace = workspace
        self.audit_path = log_dir / "audit.jsonl"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path)
        self._seq = self._load_seq()

    def _load_seq(self) -> int:
        if not self.audit_path.exists():
            return 0
        lines = [ln for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return len(lines)

    def log_event(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
        self._seq += 1
        rec = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "detail": detail or {},
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM chemo_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO chemo_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_checkpoints(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT cycle, parent_digest, handoff_digest, patients_json FROM cycle_checkpoints"
        ).fetchall()
        out = {}
        for cycle, parent_digest, handoff_digest, p_json in rows:
            out[cycle] = {
                "cycle": cycle,
                "parent_digest": parent_digest,
                "handoff_digest": handoff_digest,
                "patients": json.loads(p_json),
            }
        return out


def make_handler(state: ChemoRegistryState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send(self, status: int, body: dict, log_path: str | None = None, detail: dict | None = None):
            raw = json.dumps(body, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            if log_path is not None:
                state.log_event(self.command, log_path, status, detail)

        def _read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else None
            except Exception:
                return None

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, {"status": "ok", "service": "chemo_cont"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/chemo/status":
                    cps = state.get_checkpoints(conn)
                    self._send(
                        200,
                        {
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "sealed": state.get_meta(conn, "sealed") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_cycles": [c for c in CYCLE_ORDER if c in cps],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/chemo/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            410,
                            {"error": "opening_locked_after_cycle1_handoff"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "genesis_digest": GENESIS_DIGEST,
                            "cycle_order": list(CYCLE_ORDER),
                            "patients": OPENING_PATIENTS,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/chemo/labs/"):
                    cycle = path.split("/")[-1]
                    if cycle not in CYCLE_LABS:
                        self._send(404, {"error": f"unknown_cycle:{cycle}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"cycle": cycle, "labs": CYCLE_LABS[cycle]},
                        log_path=path,
                        detail={"cycle": cycle},
                    )
                    return

                if path.startswith("/api/chemo/checkpoint/"):
                    cycle = path.split("/")[-1]
                    cps = state.get_checkpoints(conn)
                    if cycle not in cps:
                        self._send(404, {"error": f"checkpoint_not_found:{cycle}"}, log_path=path)
                        return
                    self._send(200, cps[cycle], log_path=path, detail={"cycle": cycle})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/chemo/handoff":
                    cycle = body.get("cycle")
                    parent_digest = body.get("parent_digest")
                    patients = body.get("patients")

                    if cycle not in CYCLE_ORDER:
                        self._send(400, {"error": "invalid_cycle"}, log_path=path, detail={"cycle": cycle})
                        return
                    cps = state.get_checkpoints(conn)
                    if cycle in cps:
                        self._send(409, {"error": f"cycle_already_committed:{cycle}"}, log_path=path, detail={"cycle": cycle})
                        return

                    expected_idx = len(cps)
                    if CYCLE_ORDER[expected_idx] != cycle:
                        self._send(
                            409,
                            {"error": "out_of_order_cycle", "expected_cycle": CYCLE_ORDER[expected_idx]},
                            log_path=path,
                            detail={"cycle": cycle, "expected_cycle": CYCLE_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else cps[CYCLE_ORDER[expected_idx - 1]]["handoff_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"cycle": cycle, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(patients, dict) or set(patients.keys()) != set(OPENING_PATIENTS.keys()):
                        self._send(400, {"error": "patients_incomplete"}, log_path=path, detail={"cycle": cycle})
                        return

                    normalized = {}
                    for pid in sorted(OPENING_PATIENTS.keys()):
                        entry = patients[pid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_entry:{pid}"}, log_path=path, detail={"cycle": cycle})
                            return
                        try:
                            normalized[pid] = {
                                "cum_dose_mg_m2": round(float(entry["cum_dose_mg_m2"]), 1),
                                "anc_k_ul": round(float(entry["anc_k_ul"]), 2),
                                "plt_k_ul": int(entry["plt_k_ul"]),
                                "dose_level_pct": int(entry["dose_level_pct"]),
                                "cycle_status": str(entry["cycle_status"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{pid}"}, log_path=path, detail={"cycle": cycle})
                            return

                    digest = canonical_digest(cycle, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO cycle_checkpoints (cycle, parent_digest, handoff_digest, patients_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (cycle, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "cycle": cycle,
                            "parent_digest": parent_digest,
                            "handoff_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"cycle": cycle, "handoff_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/chemo/seal":
                    cps = state.get_checkpoints(conn)
                    if "CYCLE_3" not in cps:
                        self._send(409, {"error": "cycle3_handoff_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "sealed") == "1":
                        self._send(409, {"error": "already_sealed"}, log_path=path)
                        return
                    final_digest = body.get("final_handoff_digest")
                    if final_digest != cps["CYCLE_3"]["handoff_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "sealed", "1")
                    conn.commit()
                    chain = {c: cps[c]["handoff_digest"] for c in CYCLE_ORDER}
                    self._send(
                        200,
                        {"sealed": True, "cycle_digests": chain},
                        log_path=path,
                        detail={"final_handoff_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8980)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/chemo_cont/chemo.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = ChemoRegistryState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
