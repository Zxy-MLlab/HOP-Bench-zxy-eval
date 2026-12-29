#!/usr/bin/env python3
"""Root HTTP + SQLite service for Surgical Pathology Cold-Chain Continuity (m08-med-19-realxuzijun)."""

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

from path_cassettes import GENESIS_DIGEST, OPENING_CASSETTES, STATION_EVENTS, STATION_ORDER

DB_LOCK = threading.Lock()


def canonical_digest(station: str, parent_digest: str, cassettes: dict) -> str:
    payload = {
        "station": station,
        "parent_digest": parent_digest,
        "cassettes": cassettes,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS coldchain_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS station_transfers (
                station TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                transfer_digest TEXT NOT NULL,
                cassettes_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO coldchain_meta (k, v) VALUES ('opening_locked', '0')")
        conn.execute("INSERT OR IGNORE INTO coldchain_meta (k, v) VALUES ('signed_out', '0')")
        conn.execute("INSERT OR IGNORE INTO coldchain_meta (k, v) VALUES ('wipe_count', '0')")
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


class PathChainState:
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
        row = conn.execute("SELECT v FROM coldchain_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO coldchain_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_transfers(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT station, parent_digest, transfer_digest, cassettes_json FROM station_transfers"
        ).fetchall()
        out = {}
        for station, parent_digest, transfer_digest, cass_json in rows:
            out[station] = {
                "station": station,
                "parent_digest": parent_digest,
                "transfer_digest": transfer_digest,
                "cassettes": json.loads(cass_json),
            }
        return out


def make_handler(state: PathChainState):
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
                self._send(200, {"status": "ok", "service": "path_chain"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/path/status":
                    trs = state.get_transfers(conn)
                    self._send(
                        200,
                        {
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "signed_out": state.get_meta(conn, "signed_out") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_stations": [s for s in STATION_ORDER if s in trs],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/path/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            403,
                            {"error": "opening_locked_after_grossing_transfer"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "genesis_digest": GENESIS_DIGEST,
                            "station_order": list(STATION_ORDER),
                            "cassettes": OPENING_CASSETTES,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/path/events/"):
                    station = path.split("/")[-1]
                    if station not in STATION_EVENTS:
                        self._send(404, {"error": f"unknown_station:{station}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"station": station, "events": STATION_EVENTS[station]},
                        log_path=path,
                        detail={"station": station},
                    )
                    return

                if path.startswith("/api/path/custody/"):
                    station = path.split("/")[-1]
                    trs = state.get_transfers(conn)
                    if station not in trs:
                        self._send(404, {"error": f"custody_not_found:{station}"}, log_path=path)
                        return
                    self._send(200, trs[station], log_path=path, detail={"station": station})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/path/transfer":
                    station = body.get("station")
                    parent_digest = body.get("parent_digest")
                    cassettes = body.get("cassettes")

                    if station not in STATION_ORDER:
                        self._send(400, {"error": "invalid_station"}, log_path=path, detail={"station": station})
                        return
                    trs = state.get_transfers(conn)
                    if station in trs:
                        self._send(409, {"error": f"station_already_committed:{station}"}, log_path=path, detail={"station": station})
                        return

                    expected_idx = len(trs)
                    if STATION_ORDER[expected_idx] != station:
                        self._send(
                            409,
                            {"error": "out_of_order_station", "expected_station": STATION_ORDER[expected_idx]},
                            log_path=path,
                            detail={"station": station, "expected_station": STATION_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else trs[STATION_ORDER[expected_idx - 1]]["transfer_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"station": station, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(cassettes, dict) or set(cassettes.keys()) != set(OPENING_CASSETTES.keys()):
                        self._send(400, {"error": "cassettes_incomplete"}, log_path=path, detail={"station": station})
                        return

                    normalized = {}
                    for cid in sorted(OPENING_CASSETTES.keys()):
                        entry = cassettes[cid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_entry:{cid}"}, log_path=path, detail={"station": station})
                            return
                        try:
                            normalized[cid] = {
                                "cold_ischemia_min": int(entry["cold_ischemia_min"]),
                                "formalin_fix_hr": round(float(entry["formalin_fix_hr"]), 1),
                                "chamber_temp_c": round(float(entry["chamber_temp_c"]), 1),
                                "excursion_events": int(entry["excursion_events"]),
                                "integrity_status": str(entry["integrity_status"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{cid}"}, log_path=path, detail={"station": station})
                            return

                    digest = canonical_digest(station, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO station_transfers (station, parent_digest, transfer_digest, cassettes_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (station, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "station": station,
                            "parent_digest": parent_digest,
                            "transfer_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"station": station, "transfer_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/path/signout":
                    trs = state.get_transfers(conn)
                    if "MICROSCOPY" not in trs:
                        self._send(409, {"error": "microscopy_transfer_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "signed_out") == "1":
                        self._send(409, {"error": "already_signed_out"}, log_path=path)
                        return
                    final_digest = body.get("final_digest")
                    if final_digest != trs["MICROSCOPY"]["transfer_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "signed_out", "1")
                    conn.commit()
                    chain = {s: trs[s]["transfer_digest"] for s in STATION_ORDER}
                    self._send(
                        200,
                        {"signed_out": True, "chain_digests": chain},
                        log_path=path,
                        detail={"final_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8984)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/path_chain/path_chain.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = PathChainState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
