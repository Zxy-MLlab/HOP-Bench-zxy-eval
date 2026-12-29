#!/usr/bin/env python3
"""Root-isolated 4-window Clinical Radiology Radiation-Dose HTTP+SQLite service (m04-med-13-fyzev)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import rad_seed as S

WINDOWS = ["W1", "W2", "W3", "W4"]


class RadDoseStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "rad_registry.db"
        self.log_file = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._session_open = False
        self._staged_suites: list[str] = []
        self._staged_exams: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS rad_suites (
                    suite_id TEXT PRIMARY KEY,
                    modality TEXT NOT NULL,
                    exam_count INTEGER NOT NULL,
                    excess_dlp_events INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS rad_registry_seals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    session_id TEXT NOT NULL,
                    stage_ticket TEXT NOT NULL,
                    active_suites_json TEXT NOT NULL,
                    total_exams INTEGER NOT NULL,
                    total_dose_risk_index INTEGER NOT NULL,
                    registry_seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM rad_suites")
            conn.executemany(
                "INSERT INTO rad_suites(suite_id, modality, exam_count, excess_dlp_events) VALUES (?, ?, ?, ?)",
                [(d["suite_id"], d["modality"], d["exam_count"], d["excess_dlp_events"]) for d in S.SUITES],
            )
            conn.commit()

    def open_session(self) -> str:
        with self.lock:
            self._session_open = True
            return S.SESSION_ID

    def list_suites(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT suite_id, modality, exam_count, excess_dlp_events FROM rad_suites ORDER BY suite_id"
            ).fetchall()
        return [
            {"suite_id": r[0], "modality": r[1], "exam_count": r[2], "excess_dlp_events": r[3]}
            for r in rows
        ]

    def stage_summary(self, session_id: str, active_suites: list[str], total_exams: int) -> str | None:
        with self.lock:
            if not self._session_open or session_id != S.SESSION_ID:
                return None
            self._staged_suites = sorted(active_suites)
            self._staged_exams = int(total_exams)
            return S.STAGE_TICKET

    def seal_registry(self, stage_ticket: str, total_dose_risk_index: int) -> bool:
        with self.lock:
            if stage_ticket != S.STAGE_TICKET or not self._staged_suites:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO rad_registry_seals(
                        ts, session_id, stage_ticket, active_suites_json,
                        total_exams, total_dose_risk_index, registry_seal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        round(time.time(), 3),
                        S.SESSION_ID,
                        stage_ticket,
                        json.dumps(self._staged_suites),
                        self._staged_exams,
                        int(total_dose_risk_index),
                        S.REGISTRY_SEAL,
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


def build_window_stream(window: str) -> list[dict]:
    records = [
        {
            "directive_type": "DICOM_RDSR_TELEMETRY",
            "window": window,
            "seq": i,
            "suite_ref": f"RAD-0{(i % 8) + 1}",
            "physicist_id": f"MP-{(i % 6) + 1:02d}",
            "note": (
                f"[{window} DICOM RDSR Verification #{i:03d}] CTDIvol, DLP phantom baseline, and "
                f"kVp/mAs exposure audit for acquisition batch #{(i % 15) + 1} within ACR DRL tolerance; "
                f"no phantom drift surge, exam backfill, calibration lockout, or artifact retraction."
            ),
        }
        for i in range(1, 280)
    ]
    records.insert(117 + WINDOWS.index(window) * 14, S.WINDOW_DIRECTIVES[window])
    return records


def make_handler(store: RadDoseStore):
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
            if path == "/api/rad/suites":
                self.send_json(200, {"windows": WINDOWS, "suites": store.list_suites()})
                return
            if path == "/api/rad/modality-limits":
                self.send_json(200, {"standard": "ACR-DRL-2026", "weights": S.MODALITY_WEIGHTS})
                return
            if path.startswith("/api/rad/windows/"):
                w = path.split("/")[-1].upper()
                if w not in WINDOWS:
                    self.send_json(404, {"error": "unknown_window"})
                    return
                self.send_json(200, {"window": w, "records": build_window_stream(w)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/rad/session/open":
                sid = store.open_session()
                self.send_json(200, {"status": "OPENED", "session_id": sid}, body)
                return
            if path == "/api/rad/stage":
                sid = str(body.get("session_id", ""))
                active = sorted(body.get("active_suites") or [])
                exams = int(body.get("total_exams", -1))
                tkt = store.stage_summary(sid, active, exams)
                if not tkt:
                    self.send_json(400, {"error": "invalid_session"}, body)
                    return
                self.send_json(200, {"status": "STAGED", "stage_ticket": tkt}, body)
                return
            if path == "/api/rad/seal":
                tkt = str(body.get("stage_ticket", ""))
                idx_val = int(body.get("total_dose_risk_index", -1))
                if not store.seal_registry(tkt, idx_val):
                    self.send_json(400, {"error": "invalid_stage_ticket"}, body)
                    return
                self.send_json(200, {"status": "SEALED", "registry_seal": S.REGISTRY_SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9045)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(RadDoseStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
