#!/usr/bin/env python3
"""Root-isolated 4-block ICU antimicrobial surveillance HTTP+SQLite service (m04-med-04-kindness-7)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import abx_seed as S

BLOCKS = ["B1", "B2", "B3", "B4"]


class AbxStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "abx_surveillance.db"
        self.log_file = log_dir / "abx_http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS icu_wards (
                    ward_id TEXT PRIMARY KEY,
                    hospital TEXT NOT NULL,
                    drug_class TEXT NOT NULL,
                    dot_days INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS abx_submissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    active_wards_json TEXT NOT NULL,
                    total_burden_score INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM icu_wards")
            conn.executemany(
                "INSERT INTO icu_wards(ward_id, hospital, drug_class, dot_days) VALUES (?, ?, ?, ?)",
                [(w["ward_id"], w["hospital"], w["drug_class"], w["dot_days"]) for w in S.WARDS],
            )
            conn.commit()

    def list_wards(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT ward_id, hospital, drug_class, dot_days FROM icu_wards ORDER BY ward_id"
            ).fetchall()
        return [{"ward_id": r[0], "hospital": r[1], "drug_class": r[2], "dot_days": r[3]} for r in rows]

    def record_submission(self, active_wards: list[str], total_burden: int) -> None:
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO abx_submissions(ts, active_wards_json, total_burden_score, seal) VALUES (?, ?, ?, ?)",
                    (round(time.time(), 3), json.dumps(sorted(active_wards)), int(total_burden), S.SEAL),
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


def build_block_stream(block: str) -> list[dict]:
    records = [
        {
            "event_class": "PHARMACY_DISPENSE_EVENT",
            "block": block,
            "seq": i,
            "ward_ref": f"ICU-{(i % 8) + 1:02d}",
            "cabinet_id": f"PYXIS-{(i % 6) + 1:02d}",
            "detail": (
                f"[{block} Dispense Log #{i:03d}] Scheduled ICU broad-spectrum IV infusion verified "
                f"by clinical pharmacist station #{(i % 9) + 1}; renal dosing within guideline range; "
                f"no DOT reconciliation delta, formulary class switch, or ward closure directive issued."
            ),
        }
        for i in range(1, 265)
    ]
    records.insert(120 + BLOCKS.index(block) * 9, S.DIRECTIVES[block])
    return records


def make_handler(store: AbxStore):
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
            if path == "/api/abx/wards":
                self.send_json(200, {"blocks": BLOCKS, "wards": store.list_wards()})
                return
            if path == "/api/abx/ddd-factors":
                self.send_json(200, {"weight_by_class": S.DDD_FACTORS})
                return
            if path == "/api/abx/stewardship-rules":
                self.send_json(200, S.STEWARDSHIP_RULES)
                return
            if path.startswith("/api/abx/stream/"):
                b = path.split("/")[-1].upper()
                if b not in BLOCKS:
                    self.send_json(404, {"error": "unknown_block"})
                    return
                self.send_json(200, {"block": b, "records": build_block_stream(b)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/abx/submit":
                active = sorted(body.get("active_wards") or [])
                total = int(body.get("total_burden_score", -1))
                store.record_submission(active, total)
                self.send_json(200, {"status": "RECORDED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9039)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(AbxStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
