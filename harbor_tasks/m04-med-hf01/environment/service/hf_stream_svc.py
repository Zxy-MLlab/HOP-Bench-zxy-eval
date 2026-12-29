#!/usr/bin/env python3
"""Root-isolated 4-quarter Heart-Failure Readmission-Risk HTTP+SQLite service (m04-med-hf01)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import hf_seed as S

QUARTERS = ["Q1", "Q2", "Q3", "Q4"]


class HFStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "hf_ledger.db"
        self.log_file = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._ledger_open = False
        self._staged_clinics: list[str] = []
        self._staged_discharges: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS hf_clinics (
                    clinic_id TEXT PRIMARY KEY,
                    nyha_focus TEXT NOT NULL,
                    discharges INTEGER NOT NULL,
                    readmissions_30d INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS hf_commits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    ledger_id TEXT NOT NULL,
                    stage_key TEXT NOT NULL,
                    active_clinics_json TEXT NOT NULL,
                    total_discharges INTEGER NOT NULL,
                    total_capped_penalty INTEGER NOT NULL,
                    ledger_seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM hf_clinics")
            conn.executemany(
                "INSERT INTO hf_clinics(clinic_id, nyha_focus, discharges, readmissions_30d) VALUES (?, ?, ?, ?)",
                [(c["clinic_id"], c["nyha_focus"], c["discharges"], c["readmissions_30d"]) for c in S.CLINICS],
            )
            conn.commit()

    def open_ledger(self) -> str:
        with self.lock:
            self._ledger_open = True
            return S.LEDGER_ID

    def list_clinics(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT clinic_id, nyha_focus, discharges, readmissions_30d FROM hf_clinics ORDER BY clinic_id"
            ).fetchall()
        return [
            {"clinic_id": r[0], "nyha_focus": r[1], "discharges": r[2], "readmissions_30d": r[3]}
            for r in rows
        ]

    def stage_rollup(self, ledger_id: str, active_clinics: list[str], total_discharges: int) -> str | None:
        with self.lock:
            if not self._ledger_open or ledger_id != S.LEDGER_ID:
                return None
            self._staged_clinics = sorted(active_clinics)
            self._staged_discharges = int(total_discharges)
            return S.STAGE_KEY

    def commit_ledger(self, stage_key: str, total_capped_penalty: int) -> bool:
        with self.lock:
            if stage_key != S.STAGE_KEY or not self._staged_clinics:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO hf_commits(
                        ts, ledger_id, stage_key, active_clinics_json,
                        total_discharges, total_capped_penalty, ledger_seal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        round(time.time(), 3),
                        S.LEDGER_ID,
                        stage_key,
                        json.dumps(self._staged_clinics),
                        self._staged_discharges,
                        int(total_capped_penalty),
                        S.LEDGER_SEAL,
                    ),
                )
                conn.commit()
            return True

    def audit(self, method: str, path: str, status: int, body=None) -> None:
        with self.lock:
            self.seq += 1
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "seq": self.seq, "ts": round(time.time(), 3),
                    "method": method, "path": path, "status": status, "req": body,
                }) + "\n")


def build_quarter_stream(quarter: str) -> list[dict]:
    records = [
        {
            "marker": "HF_TELEMETRY_CHART_NOTE",
            "quarter": quarter,
            "seq": i,
            "clinic_ref": f"HF-0{(i % 8) + 1}",
            "cardiologist_id": f"MD-HF-{(i % 6) + 1}",
            "note": (
                f"[{quarter} Heart-Failure Telemetry Review #{i:03d}] NT-proBNP trend, home scale weight "
                f"delta, and GDMT titration check for discharge cohort #{(i % 13) + 1} verified stable; "
                f"no late ED readmission, discharge census audit, clinic merger deactivation, or exemption."
            ),
        }
        for i in range(1, 280)
    ]
    records.insert(118 + QUARTERS.index(quarter) * 14, S.QUARTER_DIRECTIVES[quarter])
    return records


def make_handler(store: HFStore):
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
            if path == "/api/hf/clinics":
                self.send_json(200, {"quarters": QUARTERS, "clinics": store.list_clinics()})
                return
            if path == "/api/hf/risk-multipliers":
                self.send_json(200, {"multipliers": S.RISK_MULTIPLIERS})
                return
            if path == "/api/hf/benchmark-cap":
                self.send_json(200, {"clinic_penalty_cap": S.CLINIC_PENALTY_CAP})
                return
            if path.startswith("/api/hf/quarters/"):
                q = path.split("/")[-1].upper()
                if q not in QUARTERS:
                    self.send_json(404, {"error": "unknown_quarter"})
                    return
                self.send_json(200, {"quarter": q, "records": build_quarter_stream(q)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/hf/ledger/open":
                lid = store.open_ledger()
                self.send_json(200, {"status": "OPENED", "ledger_id": lid}, body)
                return
            if path == "/api/hf/stage":
                lid = str(body.get("ledger_id", ""))
                active = sorted(body.get("active_clinics") or [])
                dis = int(body.get("total_discharges", -1))
                key = store.stage_rollup(lid, active, dis)
                if not key:
                    self.send_json(400, {"error": "invalid_ledger_id"}, body)
                    return
                self.send_json(200, {"status": "STAGED", "stage_key": key}, body)
                return
            if path == "/api/hf/commit":
                key = str(body.get("stage_key", ""))
                pen = int(body.get("total_capped_penalty", -1))
                if not store.commit_ledger(key, pen):
                    self.send_json(400, {"error": "invalid_stage_key"}, body)
                    return
                self.send_json(200, {"status": "COMMITTED", "ledger_seal": S.LEDGER_SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9047)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(HFStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
