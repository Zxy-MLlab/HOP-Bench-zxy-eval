#!/usr/bin/env python3
"""Root-isolated 4-cohort SSI surveillance streaming HTTP+SQLite service (m04-med-11-lh)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import ssi_seed as S

COHORTS = ["C1", "C2", "C3", "C4"]


class SSIStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "ssi_ledger.db"
        self.log_file = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._window_open = False
        self._staged_depts: list[str] = []
        self._staged_procs: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS ssi_departments (
                    dept_id TEXT PRIMARY KEY,
                    specialty TEXT NOT NULL,
                    procedures INTEGER NOT NULL,
                    observed_ssi INTEGER NOT NULL,
                    risk_tier TEXT NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS ssi_filings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    window_id TEXT NOT NULL,
                    stage_token TEXT NOT NULL,
                    active_depts_json TEXT NOT NULL,
                    total_procedures INTEGER NOT NULL,
                    total_weighted_burden INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM ssi_departments")
            conn.executemany(
                "INSERT INTO ssi_departments(dept_id, specialty, procedures, observed_ssi, risk_tier) VALUES (?, ?, ?, ?, ?)",
                [(d["dept_id"], d["specialty"], d["procedures"], d["observed_ssi"], d["risk_tier"]) for d in S.DEPARTMENTS],
            )
            conn.commit()

    def open_window(self) -> str:
        with self.lock:
            self._window_open = True
            return S.WINDOW_ID

    def list_departments(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT dept_id, specialty, procedures, observed_ssi, risk_tier FROM ssi_departments ORDER BY dept_id"
            ).fetchall()
        return [
            {"dept_id": r[0], "specialty": r[1], "procedures": r[2], "observed_ssi": r[3], "risk_tier": r[4]}
            for r in rows
        ]

    def stage_rollup(self, window_id: str, active_depts: list[str], total_procedures: int) -> str | None:
        with self.lock:
            if not self._window_open or window_id != S.WINDOW_ID:
                return None
            self._staged_depts = sorted(active_depts)
            self._staged_procs = int(total_procedures)
            return S.STAGE_TOKEN

    def commit_filing(self, stage_token: str, total_weighted_burden: int) -> bool:
        with self.lock:
            if stage_token != S.STAGE_TOKEN or not self._staged_depts:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO ssi_filings(
                        ts, window_id, stage_token, active_depts_json,
                        total_procedures, total_weighted_burden, seal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        round(time.time(), 3),
                        S.WINDOW_ID,
                        stage_token,
                        json.dumps(self._staged_depts),
                        self._staged_procs,
                        int(total_weighted_burden),
                        S.FILING_SEAL,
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


def build_cohort_stream(cohort: str) -> list[dict]:
    records = [
        {
            "flag": "POSTOP_CHART_SCREEN",
            "cohort": cohort,
            "seq": i,
            "dept_ref": f"SURG-0{(i % 8) + 1}",
            "nurse_reviewer": f"IP-RN-{(i % 7) + 1}",
            "note": (
                f"[{cohort} Post-Op 30-Day Review #{i:03d}] Incision assessment, antimicrobial prophylaxis "
                f"timing, and discharge microbiology feed for operative batch #{(i % 14) + 1} cleared; "
                f"no late culture confirmation, procedure count adjustment, ward diversion, or retraction."
            ),
        }
        for i in range(1, 275)
    ]
    records.insert(123 + COHORTS.index(cohort) * 12, S.COHORT_DIRECTIVES[cohort])
    return records


def make_handler(store: SSIStore):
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
            if path == "/api/ssi/departments":
                self.send_json(200, {"cohorts": COHORTS, "departments": store.list_departments()})
                return
            if path == "/api/ssi/risk-weights":
                self.send_json(200, {"framework": "NHSN-SSI-2026", "weights": S.RISK_WEIGHTS})
                return
            if path.startswith("/api/ssi/cohorts/"):
                c = path.split("/")[-1].upper()
                if c not in COHORTS:
                    self.send_json(404, {"error": "unknown_cohort"})
                    return
                self.send_json(200, {"cohort": c, "records": build_cohort_stream(c)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/ssi/window/open":
                wid = store.open_window()
                self.send_json(200, {"status": "OPENED", "window_id": wid}, body)
                return
            if path == "/api/ssi/stage":
                wid = str(body.get("window_id", ""))
                active = sorted(body.get("active_departments") or [])
                procs = int(body.get("total_procedures", -1))
                tok = store.stage_rollup(wid, active, procs)
                if not tok:
                    self.send_json(400, {"error": "invalid_window"}, body)
                    return
                self.send_json(200, {"status": "STAGED", "stage_token": tok}, body)
                return
            if path == "/api/ssi/commit":
                tok = str(body.get("stage_token", ""))
                burden = int(body.get("total_weighted_burden", -1))
                if not store.commit_filing(tok, burden):
                    self.send_json(400, {"error": "invalid_stage_token"}, body)
                    return
                self.send_json(200, {"status": "COMMITTED", "seal": S.FILING_SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9043)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(SSIStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
