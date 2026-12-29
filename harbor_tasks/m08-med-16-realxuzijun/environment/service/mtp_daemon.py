#!/usr/bin/env python3
"""Root HTTP + SQLite daemon for Trauma Center Massive Transfusion 3-Phase Handoff (m08-med-16-realxuzijun)."""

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

from mtp_bays import GENESIS_DIGEST, OPENING_BAYS, PHASE_ORDER, PHASE_ORDERS

DB_LOCK = threading.Lock()


def canonical_digest(phase: str, parent_digest: str, bays: dict) -> str:
    payload = {
        "phase": phase,
        "parent_digest": parent_digest,
        "bays": bays,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS mtp_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS phase_handoffs (
                phase TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                handoff_digest TEXT NOT NULL,
                bays_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO mtp_meta (k, v) VALUES ('opening_locked', '0')")
        conn.execute("INSERT OR IGNORE INTO mtp_meta (k, v) VALUES ('closed', '0')")
        conn.execute("INSERT OR IGNORE INTO mtp_meta (k, v) VALUES ('wipe_count', '0')")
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


class MTPState:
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
        row = conn.execute("SELECT v FROM mtp_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO mtp_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_handoffs(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT phase, parent_digest, handoff_digest, bays_json FROM phase_handoffs"
        ).fetchall()
        out = {}
        for phase, parent_digest, handoff_digest, bays_json in rows:
            out[phase] = {
                "phase": phase,
                "parent_digest": parent_digest,
                "handoff_digest": handoff_digest,
                "bays": json.loads(bays_json),
            }
        return out


def make_handler(state: MTPState):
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
                self._send(200, {"status": "ok", "service": "mtp_ho"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/mtp/status":
                    hfs = state.get_handoffs(conn)
                    self._send(
                        200,
                        {
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "closed": state.get_meta(conn, "closed") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_phases": [p for p in PHASE_ORDER if p in hfs],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/mtp/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            403,
                            {"error": "opening_locked_after_ed_arrival_handoff"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "genesis_digest": GENESIS_DIGEST,
                            "phase_order": list(PHASE_ORDER),
                            "bays": OPENING_BAYS,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/mtp/orders/"):
                    phase = path.split("/")[-1]
                    if phase not in PHASE_ORDERS:
                        self._send(404, {"error": f"unknown_phase:{phase}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"phase": phase, "orders": PHASE_ORDERS[phase]},
                        log_path=path,
                        detail={"phase": phase},
                    )
                    return

                if path.startswith("/api/mtp/checkpoint/"):
                    phase = path.split("/")[-1]
                    hfs = state.get_handoffs(conn)
                    if phase not in hfs:
                        self._send(404, {"error": f"checkpoint_not_found:{phase}"}, log_path=path)
                        return
                    self._send(200, hfs[phase], log_path=path, detail={"phase": phase})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/mtp/handoff":
                    phase = body.get("phase")
                    parent_digest = body.get("parent_digest")
                    bays = body.get("bays")

                    if phase not in PHASE_ORDER:
                        self._send(400, {"error": "invalid_phase"}, log_path=path, detail={"phase": phase})
                        return
                    hfs = state.get_handoffs(conn)
                    if phase in hfs:
                        self._send(409, {"error": f"phase_already_committed:{phase}"}, log_path=path, detail={"phase": phase})
                        return

                    expected_idx = len(hfs)
                    if PHASE_ORDER[expected_idx] != phase:
                        self._send(
                            409,
                            {"error": "out_of_order_phase", "expected_phase": PHASE_ORDER[expected_idx]},
                            log_path=path,
                            detail={"phase": phase, "expected_phase": PHASE_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else hfs[PHASE_ORDER[expected_idx - 1]]["handoff_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"phase": phase, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(bays, dict) or set(bays.keys()) != set(OPENING_BAYS.keys()):
                        self._send(400, {"error": "bays_incomplete"}, log_path=path, detail={"phase": phase})
                        return

                    normalized = {}
                    for bid in sorted(OPENING_BAYS.keys()):
                        entry = bays[bid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_entry:{bid}"}, log_path=path, detail={"phase": phase})
                            return
                        try:
                            normalized[bid] = {
                                "prbc_units": int(entry["prbc_units"]),
                                "ffp_units": int(entry["ffp_units"]),
                                "plt_packs": int(entry["plt_packs"]),
                                "crystalloid_ml": int(entry["crystalloid_ml"]),
                                "lactate_mmol": round(float(entry["lactate_mmol"]), 1),
                                "mtp_alert": str(entry["mtp_alert"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{bid}"}, log_path=path, detail={"phase": phase})
                            return

                    digest = canonical_digest(phase, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO phase_handoffs (phase, parent_digest, handoff_digest, bays_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (phase, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "phase": phase,
                            "parent_digest": parent_digest,
                            "handoff_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"phase": phase, "handoff_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/mtp/close":
                    hfs = state.get_handoffs(conn)
                    if "ICU_STABILIZE" not in hfs:
                        self._send(409, {"error": "icu_stabilize_handoff_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "closed") == "1":
                        self._send(409, {"error": "already_closed"}, log_path=path)
                        return
                    final_digest = body.get("final_digest")
                    if final_digest != hfs["ICU_STABILIZE"]["handoff_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "closed", "1")
                    conn.commit()
                    chain = {p: hfs[p]["handoff_digest"] for p in PHASE_ORDER}
                    self._send(
                        200,
                        {"closed": True, "phase_digests": chain},
                        log_path=path,
                        detail={"final_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8981)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/mtp_ho/mtp.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = MTPState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
