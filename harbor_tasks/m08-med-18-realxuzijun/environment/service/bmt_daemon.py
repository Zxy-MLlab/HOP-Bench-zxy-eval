#!/usr/bin/env python3
"""Root HTTP + SQLite daemon for Pediatric Oncology BMT Engraftment 3-Week Ledger (m08-med-18-realxuzijun)."""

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

from bmt_cohort import GENESIS_DIGEST, OPENING_COHORT, WEEK_ORDER, WEEKLY_LABS

DB_LOCK = threading.Lock()


def canonical_digest(week: str, parent_digest: str, patients: dict) -> str:
    payload = {
        "week": week,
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
            CREATE TABLE IF NOT EXISTS ledger_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS weekly_snapshots (
                week TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                handoff_digest TEXT NOT NULL,
                patients_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO ledger_meta (k, v) VALUES ('opening_locked', '0')")
        conn.execute("INSERT OR IGNORE INTO ledger_meta (k, v) VALUES ('sealed', '0')")
        conn.execute("INSERT OR IGNORE INTO ledger_meta (k, v) VALUES ('wipe_count', '0')")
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


class BmtState:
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
        row = conn.execute("SELECT v FROM ledger_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO ledger_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_snapshots(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT week, parent_digest, handoff_digest, patients_json FROM weekly_snapshots"
        ).fetchall()
        out = {}
        for week, parent_digest, handoff_digest, pat_json in rows:
            out[week] = {
                "week": week,
                "parent_digest": parent_digest,
                "handoff_digest": handoff_digest,
                "patients": json.loads(pat_json),
            }
        return out


def make_handler(state: BmtState):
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
                self._send(200, {"status": "ok", "service": "bmt_ledger"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/bmt/status":
                    snaps = state.get_snapshots(conn)
                    self._send(
                        200,
                        {
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "sealed": state.get_meta(conn, "sealed") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_weeks": [w for w in WEEK_ORDER if w in snaps],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/bmt/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            410,
                            {"error": "opening_locked_after_week1_handoff"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "genesis_digest": GENESIS_DIGEST,
                            "week_order": list(WEEK_ORDER),
                            "patients": OPENING_COHORT,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/bmt/labs/"):
                    week = path.split("/")[-1]
                    if week not in WEEKLY_LABS:
                        self._send(404, {"error": f"unknown_week:{week}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"week": week, "labs": WEEKLY_LABS[week]},
                        log_path=path,
                        detail={"week": week},
                    )
                    return

                if path.startswith("/api/bmt/snapshot/"):
                    week = path.split("/")[-1]
                    snaps = state.get_snapshots(conn)
                    if week not in snaps:
                        self._send(404, {"error": f"snapshot_not_found:{week}"}, log_path=path)
                        return
                    self._send(200, snaps[week], log_path=path, detail={"week": week})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/bmt/handoff":
                    week = body.get("week")
                    parent_digest = body.get("parent_digest")
                    patients = body.get("patients")

                    if week not in WEEK_ORDER:
                        self._send(400, {"error": "invalid_week"}, log_path=path, detail={"week": week})
                        return
                    snaps = state.get_snapshots(conn)
                    if week in snaps:
                        self._send(409, {"error": f"week_already_committed:{week}"}, log_path=path, detail={"week": week})
                        return

                    expected_idx = len(snaps)
                    if WEEK_ORDER[expected_idx] != week:
                        self._send(
                            409,
                            {"error": "out_of_order_week", "expected_week": WEEK_ORDER[expected_idx]},
                            log_path=path,
                            detail={"week": week, "expected_week": WEEK_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else snaps[WEEK_ORDER[expected_idx - 1]]["handoff_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"week": week, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(patients, dict) or set(patients.keys()) != set(OPENING_COHORT.keys()):
                        self._send(400, {"error": "patients_incomplete"}, log_path=path, detail={"week": week})
                        return

                    normalized = {}
                    for pid in sorted(OPENING_COHORT.keys()):
                        entry = patients[pid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_entry:{pid}"}, log_path=path, detail={"week": week})
                            return
                        try:
                            normalized[pid] = {
                                "anc_cells_ul": int(entry["anc_cells_ul"]),
                                "platelets_k_ul": int(entry["platelets_k_ul"]),
                                "donor_chimerism_pct": round(float(entry["donor_chimerism_pct"]), 1),
                                "gvhd_grade": int(entry["gvhd_grade"]),
                                "consec_anc_ge_500": int(entry["consec_anc_ge_500"]),
                                "engraftment_tier": str(entry["engraftment_tier"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{pid}"}, log_path=path, detail={"week": week})
                            return

                    digest = canonical_digest(week, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO weekly_snapshots (week, parent_digest, handoff_digest, patients_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (week, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "week": week,
                            "parent_digest": parent_digest,
                            "handoff_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"week": week, "handoff_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/bmt/seal":
                    snaps = state.get_snapshots(conn)
                    if "WEEK_3" not in snaps:
                        self._send(409, {"error": "week3_handoff_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "sealed") == "1":
                        self._send(409, {"error": "already_sealed"}, log_path=path)
                        return
                    final_digest = body.get("final_digest")
                    if final_digest != snaps["WEEK_3"]["handoff_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "sealed", "1")
                    conn.commit()
                    chain = {w: snaps[w]["handoff_digest"] for w in WEEK_ORDER}
                    self._send(
                        200,
                        {"sealed": True, "chain_digests": chain},
                        log_path=path,
                        detail={"final_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8983)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/bmt_ledger/bmt_ledger.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = BmtState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
