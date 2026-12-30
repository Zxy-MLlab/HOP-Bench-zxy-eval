#!/usr/bin/env python3
"""Root HTTP + SQLite daemon for NICU Ventilator Parameter 3-Shift Continuity (m08-med-07-realxuzijun)."""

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

from nicu_bassinets import GENESIS_DIGEST, OPENING_BASSINETS, SHIFT_ORDER, SHIFT_ORDERS

DB_LOCK = threading.Lock()


def canonical_digest(shift: str, parent_digest: str, bassinets: dict) -> str:
    payload = {
        "shift": shift,
        "parent_digest": parent_digest,
        "bassinets": bassinets,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS continuity_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shift_handoffs (
                shift TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                handoff_digest TEXT NOT NULL,
                bassinets_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO continuity_meta (k, v) VALUES ('opening_locked', '0')")
        conn.execute("INSERT OR IGNORE INTO continuity_meta (k, v) VALUES ('closed', '0')")
        conn.execute("INSERT OR IGNORE INTO continuity_meta (k, v) VALUES ('wipe_count', '0')")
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


class NicuState:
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
        row = conn.execute("SELECT v FROM continuity_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO continuity_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_handoffs(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT shift, parent_digest, handoff_digest, bassinets_json FROM shift_handoffs"
        ).fetchall()
        out = {}
        for shift, parent_digest, handoff_digest, bass_json in rows:
            out[shift] = {
                "shift": shift,
                "parent_digest": parent_digest,
                "handoff_digest": handoff_digest,
                "bassinets": json.loads(bass_json),
            }
        return out


def make_handler(state: NicuState):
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
                self._send(200, {"status": "ok", "service": "nicu_shift"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/nicu/status":
                    hfs = state.get_handoffs(conn)
                    self._send(
                        200,
                        {
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "closed": state.get_meta(conn, "closed") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_shifts": [s for s in SHIFT_ORDER if s in hfs],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/nicu/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            410,
                            {"error": "opening_locked_after_day_handoff"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "genesis_digest": GENESIS_DIGEST,
                            "shift_order": list(SHIFT_ORDER),
                            "bassinets": OPENING_BASSINETS,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/nicu/orders/"):
                    shift = path.split("/")[-1]
                    if shift not in SHIFT_ORDERS:
                        self._send(404, {"error": f"unknown_shift:{shift}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"shift": shift, "orders": SHIFT_ORDERS[shift]},
                        log_path=path,
                        detail={"shift": shift},
                    )
                    return

                if path.startswith("/api/nicu/checkpoint/"):
                    shift = path.split("/")[-1]
                    hfs = state.get_handoffs(conn)
                    if shift not in hfs:
                        self._send(404, {"error": f"checkpoint_not_found:{shift}"}, log_path=path)
                        return
                    self._send(200, hfs[shift], log_path=path, detail={"shift": shift})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/nicu/handoff":
                    shift = body.get("shift")
                    parent_digest = body.get("parent_digest")
                    bassinets = body.get("bassinets")

                    if shift not in SHIFT_ORDER:
                        self._send(400, {"error": "invalid_shift"}, log_path=path, detail={"shift": shift})
                        return
                    hfs = state.get_handoffs(conn)
                    if shift in hfs:
                        self._send(409, {"error": f"shift_already_committed:{shift}"}, log_path=path, detail={"shift": shift})
                        return

                    expected_idx = len(hfs)
                    if SHIFT_ORDER[expected_idx] != shift:
                        self._send(
                            409,
                            {"error": "out_of_order_shift", "expected_shift": SHIFT_ORDER[expected_idx]},
                            log_path=path,
                            detail={"shift": shift, "expected_shift": SHIFT_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else hfs[SHIFT_ORDER[expected_idx - 1]]["handoff_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"shift": shift, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(bassinets, dict) or set(bassinets.keys()) != set(OPENING_BASSINETS.keys()):
                        self._send(400, {"error": "bassinets_incomplete"}, log_path=path, detail={"shift": shift})
                        return

                    normalized = {}
                    for bid in sorted(OPENING_BASSINETS.keys()):
                        entry = bassinets[bid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_entry:{bid}"}, log_path=path, detail={"shift": shift})
                            return
                        try:
                            normalized[bid] = {
                                "fio2_pct": int(entry["fio2_pct"]),
                                "peep_cmh2o": round(float(entry["peep_cmh2o"]), 1),
                                "pip_cmh2o": int(entry["pip_cmh2o"]),
                                "rr_bpm": int(entry["rr_bpm"]),
                                "driving_pressure": round(float(entry["driving_pressure"]), 1),
                                "oxygenation_alert": str(entry["oxygenation_alert"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{bid}"}, log_path=path, detail={"shift": shift})
                            return

                    digest = canonical_digest(shift, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO shift_handoffs (shift, parent_digest, handoff_digest, bassinets_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (shift, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "shift": shift,
                            "parent_digest": parent_digest,
                            "handoff_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"shift": shift, "handoff_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/nicu/close":
                    hfs = state.get_handoffs(conn)
                    if "NIGHT" not in hfs:
                        self._send(409, {"error": "night_handoff_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "closed") == "1":
                        self._send(409, {"error": "already_closed"}, log_path=path)
                        return
                    final_digest = body.get("final_digest")
                    if final_digest != hfs["NIGHT"]["handoff_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "closed", "1")
                    conn.commit()
                    chain = {s: hfs[s]["handoff_digest"] for s in SHIFT_ORDER}
                    self._send(
                        200,
                        {"closed": True, "chain_digests": chain},
                        log_path=path,
                        detail={"final_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8979)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/nicu_shift/nicu_shift.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = NicuState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
