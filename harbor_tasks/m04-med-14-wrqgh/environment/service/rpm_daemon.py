#!/usr/bin/env python3
"""Root-isolated 4-cycle Telehealth RPM Vital-Sign Escalation daemon (m04-med-14-wrqgh)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import rpm_seed as S

CYCLES = ["S1", "S2", "S3", "S4"]


class RPMStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "rpm_audit.db"
        self.log_file = log_dir / "cli_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._audit_open = False
        self._staged_cohorts: list[str] = []
        self._staged_patients: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS rpm_cohorts (
                    cohort_id TEXT PRIMARY KEY,
                    pathway TEXT NOT NULL,
                    enrolled_patients INTEGER NOT NULL,
                    red_alerts INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS rpm_attestations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    audit_id TEXT NOT NULL,
                    stage_ref TEXT NOT NULL,
                    active_cohorts_json TEXT NOT NULL,
                    total_enrolled_patients INTEGER NOT NULL,
                    total_net_escalation_usd INTEGER NOT NULL,
                    attestation_code TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM rpm_cohorts")
            conn.executemany(
                "INSERT INTO rpm_cohorts(cohort_id, pathway, enrolled_patients, red_alerts) VALUES (?, ?, ?, ?)",
                [(c["cohort_id"], c["pathway"], c["enrolled_patients"], c["red_alerts"]) for c in S.COHORTS],
            )
            conn.commit()

    def init_audit(self) -> str:
        with self.lock:
            self._audit_open = True
            return S.AUDIT_ID

    def list_cohorts(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT cohort_id, pathway, enrolled_patients, red_alerts FROM rpm_cohorts ORDER BY cohort_id"
            ).fetchall()
        return [
            {"cohort_id": r[0], "pathway": r[1], "enrolled_patients": r[2], "red_alerts": r[3]}
            for r in rows
        ]

    def stage_escalations(self, audit_id: str, active_cohorts: list[str], total_patients: int) -> str | None:
        with self.lock:
            if not self._audit_open or audit_id != S.AUDIT_ID:
                return None
            self._staged_cohorts = sorted(active_cohorts)
            self._staged_patients = int(total_patients)
            return S.STAGE_REF

    def finalize_audit(self, stage_ref: str, total_net_usd: int) -> bool:
        with self.lock:
            if stage_ref != S.STAGE_REF or not self._staged_cohorts:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO rpm_attestations(
                        ts, audit_id, stage_ref, active_cohorts_json,
                        total_enrolled_patients, total_net_escalation_usd, attestation_code
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        round(time.time(), 3),
                        S.AUDIT_ID,
                        stage_ref,
                        json.dumps(self._staged_cohorts),
                        self._staged_patients,
                        int(total_net_usd),
                        S.ATTESTATION_CODE,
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


def build_cycle_stream(cycle: str) -> list[dict]:
    records = [
        {
            "event_class": "CELLULAR_VITALS_HEARTBEAT",
            "cycle": cycle,
            "seq": i,
            "cohort_ref": f"RPM-0{(i % 8) + 1}",
            "nurse_pod": f"TELE-RN-{(i % 5) + 1}",
            "note": (
                f"[{cycle} RPM Telemetry Packet #{i:03d}] Home cuff BP, pulse-oximetry SpO2, and "
                f"CGM interstitial trend window #{(i % 12) + 1} nominal within chronic-care baseline; "
                f"no cluster spike, enrollment sync addition, gateway outage pause, or artifact dismissal."
            ),
        }
        for i in range(1, 280)
    ]
    records.insert(121 + CYCLES.index(cycle) * 15, S.CYCLE_DIRECTIVES[cycle])
    return records


def make_handler(store: RPMStore):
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
            if path == "/cli/cohorts":
                self.send_json(200, {"cycles": CYCLES, "cohorts": store.list_cohorts()})
                return
            if path == "/cli/triage-rates":
                self.send_json(200, {"triage_rates_usd": S.TRIAGE_RATES_USD})
                return
            if path == "/cli/sla-policy":
                self.send_json(200, S.SLA_POLICY)
                return
            if path.startswith("/cli/cycle/"):
                c = path.split("/")[-1].upper()
                if c not in CYCLES:
                    self.send_json(404, {"error": "unknown_cycle"})
                    return
                self.send_json(200, {"cycle": c, "records": build_cycle_stream(c)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/cli/init-audit":
                aid = store.init_audit()
                self.send_json(200, {"status": "INITIALIZED", "audit_id": aid}, body)
                return
            if path == "/cli/stage-escalations":
                aid = str(body.get("audit_id", ""))
                active = sorted(body.get("active_cohorts") or [])
                pats = int(body.get("total_enrolled_patients", -1))
                ref = store.stage_escalations(aid, active, pats)
                if not ref:
                    self.send_json(400, {"error": "invalid_audit_id"}, body)
                    return
                self.send_json(200, {"status": "STAGED", "stage_ref": ref}, body)
                return
            if path == "/cli/finalize-audit":
                ref = str(body.get("stage_ref", ""))
                net_usd = int(body.get("total_net_escalation_usd", -1))
                if not store.finalize_audit(ref, net_usd):
                    self.send_json(400, {"error": "invalid_stage_ref"}, body)
                    return
                self.send_json(200, {"status": "FINALIZED", "attestation_code": S.ATTESTATION_CODE}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9046)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(RPMStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
