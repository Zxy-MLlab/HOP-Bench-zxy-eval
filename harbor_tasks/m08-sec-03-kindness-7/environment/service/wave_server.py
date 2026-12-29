#!/usr/bin/env python3
"""Root HTTP + SQLite server for Multi-Region Ransomware Containment 3-Wave Rollover (m08-sec-03-kindness-7)."""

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

from wave_topology import GENESIS_DIGEST, INCIDENT_ID, OPENING_SUBNETS, WAVE_DIRECTIVES, WAVE_ORDER

DB_LOCK = threading.Lock()


def canonical_wave_digest(wave: str, parent_digest: str, subnets: dict) -> str:
    payload = {
        "wave": wave,
        "parent_digest": parent_digest,
        "subnets": subnets,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wave_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wave_rollovers (
                wave TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                rollover_digest TEXT NOT NULL,
                subnets_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO wave_meta (k, v) VALUES ('opening_locked', '0')")
        conn.execute("INSERT OR IGNORE INTO wave_meta (k, v) VALUES ('sealed', '0')")
        conn.execute("INSERT OR IGNORE INTO wave_meta (k, v) VALUES ('wipe_count', '0')")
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


class WaveState:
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
        return sum(1 for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip())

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
        row = conn.execute("SELECT v FROM wave_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO wave_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_rollovers(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT wave, parent_digest, rollover_digest, subnets_json FROM wave_rollovers"
        ).fetchall()
        out = {}
        for wave, parent_digest, rollover_digest, subnets_json in rows:
            out[wave] = {
                "wave": wave,
                "parent_digest": parent_digest,
                "rollover_digest": rollover_digest,
                "subnets": json.loads(subnets_json),
            }
        return out


def make_handler(state: WaveState):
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
                self._send(200, {"status": "ok", "service": "ransom_wave"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/wave/status":
                    rollovers = state.get_rollovers(conn)
                    self._send(
                        200,
                        {
                            "incident_id": INCIDENT_ID,
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "sealed": state.get_meta(conn, "sealed") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_waves": [w for w in WAVE_ORDER if w in rollovers],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/wave/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            403,
                            {"error": "opening_topology_locked_after_isolate"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "incident_id": INCIDENT_ID,
                            "genesis_digest": GENESIS_DIGEST,
                            "wave_order": list(WAVE_ORDER),
                            "subnets": OPENING_SUBNETS,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/wave/directives/"):
                    wave = path.split("/")[-1]
                    if wave not in WAVE_DIRECTIVES:
                        self._send(404, {"error": f"unknown_wave:{wave}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"wave": wave, "directives": WAVE_DIRECTIVES[wave]},
                        log_path=path,
                        detail={"wave": wave},
                    )
                    return

                if path.startswith("/api/wave/checkpoint/"):
                    wave = path.split("/")[-1]
                    rollovers = state.get_rollovers(conn)
                    if wave not in rollovers:
                        self._send(404, {"error": f"checkpoint_not_found:{wave}"}, log_path=path)
                        return
                    self._send(200, rollovers[wave], log_path=path, detail={"wave": wave})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/wave/rollover":
                    wave = body.get("wave")
                    parent_digest = body.get("parent_digest")
                    subnets = body.get("subnets")

                    if wave not in WAVE_ORDER:
                        self._send(400, {"error": "invalid_wave"}, log_path=path, detail={"wave": wave})
                        return

                    rollovers = state.get_rollovers(conn)
                    if wave in rollovers:
                        self._send(409, {"error": f"wave_already_committed:{wave}"}, log_path=path, detail={"wave": wave})
                        return

                    expected_idx = len(rollovers)
                    if WAVE_ORDER[expected_idx] != wave:
                        self._send(
                            409,
                            {"error": "out_of_order_wave", "expected_wave": WAVE_ORDER[expected_idx]},
                            log_path=path,
                            detail={"wave": wave, "expected_wave": WAVE_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else rollovers[WAVE_ORDER[expected_idx - 1]]["rollover_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"wave": wave, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(subnets, dict) or set(subnets.keys()) != set(OPENING_SUBNETS.keys()):
                        self._send(400, {"error": "subnets_incomplete"}, log_path=path, detail={"wave": wave})
                        return

                    normalized = {}
                    for sid in sorted(OPENING_SUBNETS.keys()):
                        entry = subnets[sid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_subnet_entry:{sid}"}, log_path=path, detail={"wave": wave})
                            return
                        try:
                            normalized[sid] = {
                                "region": str(entry["region"]),
                                "cidr": str(entry["cidr"]),
                                "tier": int(entry["tier"]),
                                "infected_hosts": int(entry["infected_hosts"]),
                                "quarantined_hosts": int(entry["quarantined_hosts"]),
                                "clean_hosts": int(entry["clean_hosts"]),
                                "egress_mode": str(entry["egress_mode"]),
                                "ransom_risk_score": round(float(entry["ransom_risk_score"]), 1),
                                "containment_status": str(entry["containment_status"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{sid}"}, log_path=path, detail={"wave": wave})
                            return

                    digest = canonical_wave_digest(wave, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO wave_rollovers (wave, parent_digest, rollover_digest, subnets_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (wave, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "wave": wave,
                            "parent_digest": parent_digest,
                            "rollover_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"wave": wave, "rollover_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/wave/seal":
                    rollovers = state.get_rollovers(conn)
                    if "RECOVER" not in rollovers:
                        self._send(409, {"error": "recover_wave_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "sealed") == "1":
                        self._send(409, {"error": "incident_already_sealed"}, log_path=path)
                        return
                    final_digest = body.get("final_digest")
                    if final_digest != rollovers["RECOVER"]["rollover_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "sealed", "1")
                    conn.commit()
                    chain = {w: rollovers[w]["rollover_digest"] for w in WAVE_ORDER}
                    self._send(
                        200,
                        {"sealed": True, "incident_id": INCIDENT_ID, "wave_digests": chain},
                        log_path=path,
                        detail={"final_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8985)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/ransom_wave/ransom_wave.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = WaveState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
