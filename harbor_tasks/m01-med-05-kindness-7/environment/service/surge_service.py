#!/usr/bin/env python3
"""HTTP+SQLite Regional ICU Bed-Surge Triage Service for m01-med-05-kindness-7."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

INCIDENT_ID = "SURGE-2026-NE05"
CALL_BUDGET = 40
MAX_WAVES = 3

INITIAL_HOSPITALS = [
    ("HOSP-01", "Mercy General Metro", "LEVEL1_HUB", 24, 22, 26),
    ("HOSP-02", "Northside Trauma Center", "LEVEL1_HUB", 20, 17, 22),
    ("HOSP-03", "Harborview Community", "COMMUNITY_SPOKE", 12, 14, 12),
    ("HOSP-04", "Cedar Valley Regional", "REGIONAL_CENTER", 16, 14, 18),
    ("HOSP-05", "Riverside Memorial", "COMMUNITY_SPOKE", 10, 11, 10),
    ("HOSP-06", "Oakridge University ICU", "LEVEL1_HUB", 22, 19, 24),
    ("HOSP-07", "Pinecrest Acute Care", "REGIONAL_CENTER", 14, 14, 15),
    ("HOSP-08", "Westgate County Hospital", "COMMUNITY_SPOKE", 12, 12, 12),
]

WAVE_EVENTS = [
    ("EVT-W1-A", 1, "HOSP-03", "ER_RESPIRATORY_SURGE", 2, "HOSP-01"),
    ("EVT-W1-B", 1, "HOSP-05", "ICU_BED_OVERFLOW", 1, "HOSP-02"),
    ("EVT-W2-A", 2, "HOSP-07", "VENTILATOR_MANIFOLD_FAILURE", 2, "HOSP-06"),
    ("EVT-W2-B", 2, "HOSP-01", "VENTILATOR_CIRCUIT_FAULT", 1, "HOSP-04"),
    ("EVT-W3-A", 3, "HOSP-08", "CRITICAL_TRAUMA_ARRIVALS", 2, "HOSP-02"),
]


class SurgeState:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.audit_path = log_dir / "icu_surge_audit.jsonl"
        self.lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS surge_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hospitals (
                    hospital_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    icu_capacity INTEGER NOT NULL,
                    occupied_beds INTEGER NOT NULL,
                    ventilators_available INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS surge_events (
                    event_id TEXT PRIMARY KEY,
                    wave_num INTEGER NOT NULL,
                    source_hospital TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    deficit_patients INTEGER NOT NULL,
                    recommended_receiver TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'OPEN'
                );
                CREATE TABLE IF NOT EXISTS transfers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave_num INTEGER NOT NULL,
                    event_id TEXT NOT NULL,
                    from_hospital TEXT NOT NULL,
                    to_hospital TEXT NOT NULL,
                    patients INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM surge_meta").fetchone()[0] == 0:
                meta = {
                    "incident_id": INCIDENT_ID,
                    "current_wave": "1",
                    "max_waves": str(MAX_WAVES),
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "finalized": "0",
                    "triage_digest": "",
                    "seq": "0",
                }
                c.executemany("INSERT INTO surge_meta(k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO hospitals(hospital_id, name, tier, icu_capacity, occupied_beds, ventilators_available) VALUES (?, ?, ?, ?, ?, ?)",
                    INITIAL_HOSPITALS,
                )
                c.executemany(
                    "INSERT INTO surge_events(event_id, wave_num, source_hospital, reason, deficit_patients, recommended_receiver, status) VALUES (?, ?, ?, ?, ?, ?, 'OPEN')",
                    WAVE_EVENTS,
                )

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM surge_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE surge_meta SET v=? WHERE k=?", (val, key))

    def _audit(self, seq: int, method: str, path: str, body: dict, status: int, wave: int, calls_used: int, detail: dict) -> None:
        rec = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "body": body,
            "status": status,
            "wave": wave,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._get_meta(c)
                seq = int(meta["seq"]) + 1
                calls = int(meta["calls_used"]) + 1
                wave = int(meta["current_wave"])
                self._set_meta(c, "seq", str(seq))
                self._set_meta(c, "calls_used", str(calls))

                if calls > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._audit(seq, method, path, body, 429, wave, calls, resp)
                    return 429, resp

                status, resp = self._dispatch(c, meta, method, path, body)
                wave_after = int(self._get_meta(c)["current_wave"])
                self._audit(seq, method, path, body, status, wave_after, calls, resp)
                return status, resp

    def _dispatch(self, c: sqlite3.Connection, meta: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        wave = int(meta["current_wave"])
        converged = meta["converged"] == "1"
        finalized = meta["finalized"] == "1"

        if method == "GET" and path == "/api/surge/status":
            overloaded = c.execute("SELECT COUNT(*) FROM hospitals WHERE occupied_beds > icu_capacity").fetchone()[0]
            open_ev = c.execute(
                "SELECT COUNT(*) FROM surge_events WHERE wave_num = ? AND status != 'RESOLVED'", (wave,)
            ).fetchone()[0]
            return 200, {
                "incident_id": INCIDENT_ID,
                "current_wave": wave,
                "max_waves": MAX_WAVES,
                "overloaded_hospitals": overloaded,
                "unresolved_wave_events": open_ev,
                "calls_used": int(meta["calls_used"]) + 1,
                "call_budget": CALL_BUDGET,
                "converged": converged,
                "finalized": finalized,
            }

        if method == "GET" and path == "/api/surge/hospitals":
            rows = c.execute("SELECT * FROM hospitals ORDER BY hospital_id").fetchall()
            out = []
            for r in rows:
                deficit = max(0, r["occupied_beds"] - r["icu_capacity"])
                spare = max(0, r["icu_capacity"] - r["occupied_beds"])
                out.append({
                    "hospital_id": r["hospital_id"],
                    "name": r["name"],
                    "tier": r["tier"],
                    "icu_capacity": r["icu_capacity"],
                    "occupied_beds": r["occupied_beds"],
                    "ventilators_available": r["ventilators_available"],
                    "deficit": deficit,
                    "spare_beds": spare,
                })
            return 200, {"wave": wave, "hospitals": out}

        if method == "GET" and path == "/api/surge/events":
            rows = c.execute(
                "SELECT * FROM surge_events WHERE wave_num = ? ORDER BY event_id", (wave,)
            ).fetchall()
            return 200, {
                "wave": wave,
                "events": [
                    {
                        "event_id": r["event_id"],
                        "wave_num": r["wave_num"],
                        "source_hospital": r["source_hospital"],
                        "reason": r["reason"],
                        "deficit_patients": r["deficit_patients"],
                        "recommended_receiver": r["recommended_receiver"],
                        "status": r["status"],
                    }
                    for r in rows
                ],
            }

        if method == "POST" and path == "/api/surge/ack-event":
            if finalized:
                return 409, {"error": "already_finalized"}
            eid = str(body.get("event_id", ""))
            row = c.execute("SELECT * FROM surge_events WHERE event_id = ?", (eid,)).fetchone()
            if not row or row["wave_num"] != wave:
                return 404, {"error": "event_not_available_in_current_wave", "event_id": eid, "wave": wave}
            if row["status"] != "OPEN":
                return 409, {"error": "event_already_acknowledged", "event_id": eid, "status": row["status"]}
            c.execute("UPDATE surge_events SET status='ACKED' WHERE event_id=?", (eid,))
            return 200, {"event_id": eid, "wave": wave, "status": "ACKED", "source_hospital": row["source_hospital"], "deficit_patients": row["deficit_patients"], "recommended_receiver": row["recommended_receiver"]}

        if method == "POST" and path == "/api/surge/transfer":
            if finalized:
                return 409, {"error": "already_finalized"}
            eid = str(body.get("event_id", ""))
            src = str(body.get("from_hospital", ""))
            dst = str(body.get("to_hospital", ""))
            pts = int(body.get("patients", 0))
            ev = c.execute("SELECT * FROM surge_events WHERE event_id = ?", (eid,)).fetchone()
            if not ev or ev["wave_num"] != wave:
                return 404, {"error": "event_not_available_in_current_wave", "event_id": eid}
            if ev["status"] != "ACKED":
                return 400, {"error": "event_must_be_acked_before_transfer", "event_id": eid, "status": ev["status"]}
            if src != ev["source_hospital"] or dst != ev["recommended_receiver"] or pts != ev["deficit_patients"]:
                return 400, {"error": "transfer_mismatch_with_protocol", "expected": {"from_hospital": ev["source_hospital"], "to_hospital": ev["recommended_receiver"], "patients": ev["deficit_patients"]}}
            dst_row = c.execute("SELECT * FROM hospitals WHERE hospital_id=?", (dst,)).fetchone()
            if not dst_row or dst_row["occupied_beds"] + pts > dst_row["icu_capacity"]:
                return 400, {"error": "receiver_insufficient_capacity", "to_hospital": dst}
            c.execute("UPDATE hospitals SET occupied_beds = occupied_beds - ? WHERE hospital_id = ?", (pts, src))
            c.execute("UPDATE hospitals SET occupied_beds = occupied_beds + ? WHERE hospital_id = ?", (pts, dst))
            c.execute("UPDATE surge_events SET status='RESOLVED' WHERE event_id=?", (eid,))
            c.execute(
                "INSERT INTO transfers(wave_num, event_id, from_hospital, to_hospital, patients) VALUES (?, ?, ?, ?, ?)",
                (wave, eid, src, dst, pts),
            )
            return 200, {"event_id": eid, "wave": wave, "from_hospital": src, "to_hospital": dst, "patients": pts, "status": "RESOLVED"}

        if method == "POST" and path == "/api/surge/advance":
            if finalized:
                return 409, {"error": "already_finalized"}
            if converged:
                return 409, {"error": "already_converged"}
            unresolved = c.execute(
                "SELECT COUNT(*) FROM surge_events WHERE wave_num = ? AND status != 'RESOLVED'", (wave,)
            ).fetchone()[0]
            overloaded = c.execute("SELECT COUNT(*) FROM hospitals WHERE occupied_beds > icu_capacity").fetchone()[0]
            if unresolved > 0 or overloaded > 0:
                return 409, {"error": "wave_not_resolved", "wave": wave, "unresolved_events": unresolved, "overloaded_hospitals": overloaded}

            if wave == 1:
                # Inject Wave 2 shocks (ventilator failures) and discharges
                c.execute("UPDATE hospitals SET icu_capacity = 12, ventilators_available = 12 WHERE hospital_id = 'HOSP-07'")
                c.execute("UPDATE hospitals SET icu_capacity = 23, ventilators_available = 23 WHERE hospital_id = 'HOSP-01'")
                c.execute("UPDATE hospitals SET occupied_beds = occupied_beds - 1 WHERE hospital_id = 'HOSP-04'")
                c.execute("UPDATE hospitals SET occupied_beds = occupied_beds - 1 WHERE hospital_id = 'HOSP-06'")
                self._set_meta(c, "current_wave", "2")
                return 200, {"advanced_to_wave": 2, "converged": False, "unlocked_events": 2, "note": "Ventilator failures at HOSP-07 and HOSP-01; discharges at HOSP-04 and HOSP-06"}

            if wave == 2:
                # Inject Wave 3 overflow and discharge
                c.execute("UPDATE hospitals SET occupied_beds = occupied_beds + 2 WHERE hospital_id = 'HOSP-08'")
                c.execute("UPDATE hospitals SET occupied_beds = occupied_beds - 1 WHERE hospital_id = 'HOSP-02'")
                self._set_meta(c, "current_wave", "3")
                return 200, {"advanced_to_wave": 3, "converged": False, "unlocked_events": 1, "note": "Critical overflow at HOSP-08; discharge at HOSP-02"}

            # Wave 3 complete -> converge
            self._set_meta(c, "converged", "1")
            return 200, {"wave": 3, "converged": True, "note": "All 3 surge waves resolved with zero ICU deficits"}

        if method == "GET" and path == "/api/surge/readiness":
            overloaded = c.execute("SELECT COUNT(*) FROM hospitals WHERE occupied_beds > icu_capacity").fetchone()[0]
            unresolved = c.execute("SELECT COUNT(*) FROM surge_events WHERE status != 'RESOLVED'").fetchone()[0]
            ready = converged and overloaded == 0 and unresolved == 0
            return 200, {"ready_to_finalize": ready, "converged": converged, "overloaded_hospitals": overloaded, "unresolved_events": unresolved}

        if method == "POST" and path == "/api/surge/finalize":
            if finalized:
                return 409, {"error": "already_finalized"}
            overloaded = c.execute("SELECT COUNT(*) FROM hospitals WHERE occupied_beds > icu_capacity").fetchone()[0]
            unresolved = c.execute("SELECT COUNT(*) FROM surge_events WHERE status != 'RESOLVED'").fetchone()[0]
            if not converged or overloaded > 0 or unresolved > 0:
                return 409, {"error": "not_converged", "converged": converged, "overloaded_hospitals": overloaded, "unresolved_events": unresolved}
            rows = c.execute("SELECT hospital_id, icu_capacity, occupied_beds FROM hospitals ORDER BY hospital_id").fetchall()
            census = {r["hospital_id"]: {"icu_capacity": r["icu_capacity"], "occupied_beds": r["occupied_beds"]} for r in rows}
            payload = f"{INCIDENT_ID}|{MAX_WAVES}|" + ",".join(
                f"{hid}:{v['icu_capacity']}:{v['occupied_beds']}" for hid, v in sorted(census.items())
            )
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "finalized", "1")
            self._set_meta(c, "triage_digest", digest)
            txs = [
                {
                    "wave": r["wave_num"],
                    "event_id": r["event_id"],
                    "from_hospital": r["from_hospital"],
                    "to_hospital": r["to_hospital"],
                    "patients": r["patients"],
                }
                for r in c.execute("SELECT wave_num, event_id, from_hospital, to_hospital, patients FROM transfers ORDER BY wave_num, event_id").fetchall()
            ]
            return 200, {
                "incident_id": INCIDENT_ID,
                "waves_completed": MAX_WAVES,
                "hospitals_monitored": len(census),
                "transfers_executed": txs,
                "final_census": census,
                "converged": True,
                "triage_digest": digest,
            }

        return 404, {"error": "unknown_endpoint", "method": method, "path": path}


def make_handler(state: SurgeState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = (json.dumps(obj) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            p = urlparse(self.path).path
            if p == "/health":
                self._send(200, {"status": "ok", "incident_id": INCIDENT_ID})
                return
            code, obj = state.handle("GET", p, {})
            self._send(code, obj)

        def do_POST(self) -> None:
            p = urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                body = json.loads(raw) if raw.strip() else {}
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            code, obj = state.handle("POST", p, body if isinstance(body, dict) else {})
            self._send(code, obj)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9007)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/icu_surge/icu_surge.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    state = SurgeState(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(state))
    srv.serve_forever()


if __name__ == "__main__":
    main()
