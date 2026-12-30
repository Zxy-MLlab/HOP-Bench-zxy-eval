#!/usr/bin/env python3
"""Root-isolated 4-quarter dialysis water-quality streaming daemon (m04-med-10-dhtaaa123)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import dial_seed as S

QUARTERS = ["Q1", "Q2", "Q3", "Q4"]


class DialStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "dialysis_audit.db"
        self.log_file = log_dir / "dial_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._session_open = False
        self._checked_centers: list[str] = []
        self._checked_exceedances: list[str] = []
        self._checked_load: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS dialysis_centers (
                    center_id TEXT PRIMARY KEY,
                    region TEXT NOT NULL,
                    stations INTEGER NOT NULL,
                    endotoxin_milli_eu INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS dialysis_seals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    session_id TEXT NOT NULL,
                    ticket TEXT NOT NULL,
                    active_centers_json TEXT NOT NULL,
                    exceedance_centers_json TEXT NOT NULL,
                    total_compliance_load INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM dialysis_centers")
            conn.executemany(
                "INSERT INTO dialysis_centers(center_id, region, stations, endotoxin_milli_eu) VALUES (?, ?, ?, ?)",
                [(c["center_id"], c["region"], c["stations"], c["endotoxin_milli_eu"]) for c in S.CENTERS],
            )
            conn.commit()

    def open_session(self) -> str:
        with self.lock:
            self._session_open = True
            return S.SESSION_ID

    def list_centers(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT center_id, region, stations, endotoxin_milli_eu FROM dialysis_centers ORDER BY center_id"
            ).fetchall()
        return [
            {"center_id": r[0], "region": r[1], "stations": r[2], "endotoxin_milli_eu": r[3]}
            for r in rows
        ]

    def check_compliance(self, session_id: str, active_centers: list[str], exceedance_centers: list[str], total_load: int) -> str | None:
        with self.lock:
            if not self._session_open or session_id != S.SESSION_ID:
                return None
            self._checked_centers = sorted(active_centers)
            self._checked_exceedances = sorted(exceedance_centers)
            self._checked_load = int(total_load)
            return S.COMPLIANCE_TICKET

    def seal_audit(self, ticket: str, total_load: int) -> bool:
        with self.lock:
            if ticket != S.COMPLIANCE_TICKET or not self._checked_centers:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO dialysis_seals(
                        ts, session_id, ticket, active_centers_json, exceedance_centers_json,
                        total_compliance_load, seal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        round(time.time(), 3),
                        S.SESSION_ID,
                        ticket,
                        json.dumps(self._checked_centers),
                        json.dumps(self._checked_exceedances),
                        int(total_load),
                        S.AUDIT_SEAL,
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
            "record_type": "ROUTINE_WATER_TELEMETRY",
            "quarter": quarter,
            "seq": i,
            "center_ref": f"DC-{101 + (i % 8)}",
            "loop_probe": f"AAMI-PROBE-{(i % 6) + 1}",
            "detail": (
                f"[{quarter} Telemetry Frame #{i:03d}] Conductivity, chlorine/chloramine residual, "
                f"and LAL endotoxin spot-check at distribution port #{(i % 10) + 1} remained within "
                f"AAMI 13959 operating band; zero membrane drift, station change, or loop quarantine issued."
            ),
        }
        for i in range(1, 275)
    ]
    records.insert(130 + QUARTERS.index(quarter) * 11, S.QUARTER_DIRECTIVES[quarter])
    return records


def make_handler(store: DialStore):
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
            if path == "/cli/centers":
                self.send_json(200, {"quarters": QUARTERS, "centers": store.list_centers()})
                return
            if path == "/cli/standards":
                self.send_json(200, {
                    "standard": "AAMI-13959-2024",
                    "action_level_milli_eu": S.ACTION_LEVEL_MILLI_EU,
                    "max_allowable_milli_eu": 500,
                })
                return
            if path.startswith("/cli/quarter/"):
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
            if path == "/cli/session-open":
                sid = store.open_session()
                self.send_json(200, {"status": "OPEN", "session_id": sid}, body)
                return
            if path == "/cli/check-compliance":
                sid = str(body.get("session_id", ""))
                active = sorted(body.get("active_centers") or [])
                exceed = sorted(body.get("exceedance_centers") or [])
                load = int(body.get("total_compliance_load", -1))
                tok = store.check_compliance(sid, active, exceed, load)
                if not tok:
                    self.send_json(400, {"error": "invalid_session"}, body)
                    return
                self.send_json(200, {"status": "CHECKED", "ticket": tok}, body)
                return
            if path == "/cli/seal-audit":
                tok = str(body.get("ticket", ""))
                load = int(body.get("total_compliance_load", -1))
                if not store.seal_audit(tok, load):
                    self.send_json(400, {"error": "invalid_ticket"}, body)
                    return
                self.send_json(200, {"status": "SEALED", "seal": S.AUDIT_SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9042)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(DialStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
