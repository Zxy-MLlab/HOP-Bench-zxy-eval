#!/usr/bin/env python3
"""Root-isolated 4-interval vaccine immunogenicity HTTP+SQLite service (m04-med-09-realxuzijun)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import imm_seed as S

INTERVALS = ["T1", "T2", "T3", "T4"]


class ImmStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "imm_cohort.db"
        self.log_file = log_dir / "imm_http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS trial_arms (
                    arm_id TEXT PRIMARY KEY,
                    adjuvant TEXT NOT NULL,
                    evaluable_n INTEGER NOT NULL,
                    mean_gmt INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS dsmb_signoffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    evaluable_arms_json TEXT NOT NULL,
                    total_immunogenicity_score INTEGER NOT NULL,
                    lock_token TEXT NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM trial_arms")
            conn.executemany(
                "INSERT INTO trial_arms(arm_id, adjuvant, evaluable_n, mean_gmt) VALUES (?, ?, ?, ?)",
                [(a["arm_id"], a["adjuvant"], a["evaluable_n"], a["mean_gmt"]) for a in S.ARMS],
            )
            conn.commit()

    def list_arms(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT arm_id, adjuvant, evaluable_n, mean_gmt FROM trial_arms ORDER BY arm_id"
            ).fetchall()
        return [{"arm_id": r[0], "adjuvant": r[1], "evaluable_n": r[2], "mean_gmt": r[3]} for r in rows]

    def record_signoff(self, evaluable_arms: list[str], total_score: int, lock_token: str) -> None:
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO dsmb_signoffs(ts, evaluable_arms_json, total_immunogenicity_score, lock_token, seal) VALUES (?, ?, ?, ?, ?)",
                    (round(time.time(), 3), json.dumps(sorted(evaluable_arms)), int(total_score), lock_token, S.SEAL),
                )
                conn.commit()

    def audit(self, method: str, path: str, status: int, body=None) -> None:
        with self.lock:
            self.seq += 1
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "seq": self.seq, "ts": round(time.time(), 3),
                    "method": method, "path": path, "status": status, "req": body,
                }) + "\n")


def build_interval_stream(interval: str) -> list[dict]:
    records = [
        {
            "event_class": "ELISA_PLATE_READOUT",
            "interval": interval,
            "seq": i,
            "arm_ref": f"ARM-{(i % 8) + 1:02d}",
            "plate_id": f"ELISA-P{(i % 12) + 1:02d}",
            "detail": (
                f"[{interval} Assay Plate #{i:03d}] Duplicate neutralizing antibody optical density "
                f"validated on central serology analyzer #{(i % 5) + 1}; CV below 8 percent QC cap; "
                f"no assay retest adjustment, protocol deviation exclusion, or futility halt recorded."
            ),
        }
        for i in range(1, 265)
    ]
    records.insert(118 + INTERVALS.index(interval) * 10, S.DIRECTIVES[interval])
    return records


def make_handler(store: ImmStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def send_json(self, code: int, obj: dict, req_body=None) -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body)
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.send_json(200, {"ok": True})
                return
            if path == "/api/imm/arms":
                self.send_json(200, {"intervals": INTERVALS, "arms": store.list_arms()})
                return
            if path == "/api/imm/assay-calibration":
                self.send_json(200, {"adjuvant_potency_weight": S.ASSAY_CALIBRATION})
                return
            if path == "/api/imm/dsmb-criteria":
                self.send_json(200, S.DSMB_CRITERIA)
                return
            if path.startswith("/api/imm/stream/"):
                iv = path.split("/")[-1].upper()
                if iv not in INTERVALS:
                    self.send_json(404, {"error": "unknown_interval"})
                    return
                self.send_json(200, {"interval": iv, "records": build_interval_stream(iv)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/imm/lock-check":
                arms = sorted(body.get("evaluable_arms") or [])
                self.send_json(200, {"lock_token": S.LOCK_TOKEN, "evaluable_count": len(arms)}, body)
                return
            if path == "/api/imm/signoff":
                arms = sorted(body.get("evaluable_arms") or [])
                total = int(body.get("total_immunogenicity_score", -1))
                tok = str(body.get("lock_token", ""))
                store.record_signoff(arms, total, tok)
                self.send_json(200, {"status": "SIGNED_OFF", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9041)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(ImmStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
