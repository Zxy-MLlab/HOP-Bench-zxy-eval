#!/usr/bin/env python3
"""Root-isolated 4-period blood-bank wastage streaming daemon (m04-med-12-lh)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import bld_seed as S

PERIODS = ["P1", "P2", "P3", "P4"]


class BloodStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "blood_audit.db"
        self.log_file = log_dir / "bld_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._recon_started = False
        self._val_sats: list[str] = []
        self._val_issued: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS blood_satellites (
                    satellite_id TEXT PRIMARY KEY,
                    campus TEXT NOT NULL,
                    component TEXT NOT NULL,
                    issued_units INTEGER NOT NULL,
                    wasted_units INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS blood_attestations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    recon_id TEXT NOT NULL,
                    val_token TEXT NOT NULL,
                    active_satellites_json TEXT NOT NULL,
                    total_issued_units INTEGER NOT NULL,
                    total_wastage_cost_usd INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM blood_satellites")
            conn.executemany(
                "INSERT INTO blood_satellites(satellite_id, campus, component, issued_units, wasted_units) VALUES (?, ?, ?, ?, ?)",
                [(s["satellite_id"], s["campus"], s["component"], s["issued_units"], s["wasted_units"]) for s in S.SATELLITES],
            )
            conn.commit()

    def start_recon(self) -> str:
        with self.lock:
            self._recon_started = True
            return S.RECON_ID

    def list_satellites(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT satellite_id, campus, component, issued_units, wasted_units FROM blood_satellites ORDER BY satellite_id"
            ).fetchall()
        return [
            {"satellite_id": r[0], "campus": r[1], "component": r[2], "issued_units": r[3], "wasted_units": r[4]}
            for r in rows
        ]

    def validate_wastage(self, recon_id: str, active_sats: list[str], total_issued: int) -> str | None:
        with self.lock:
            if not self._recon_started or recon_id != S.RECON_ID:
                return None
            self._val_sats = sorted(active_sats)
            self._val_issued = int(total_issued)
            return S.VAL_TOKEN

    def attest(self, val_token: str, total_wastage_cost_usd: int) -> bool:
        with self.lock:
            if val_token != S.VAL_TOKEN or not self._val_sats:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO blood_attestations(
                        ts, recon_id, val_token, active_satellites_json,
                        total_issued_units, total_wastage_cost_usd, seal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        round(time.time(), 3),
                        S.RECON_ID,
                        val_token,
                        json.dumps(self._val_sats),
                        self._val_issued,
                        int(total_wastage_cost_usd),
                        S.ATTEST_SEAL,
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


def build_period_stream(period: str) -> list[dict]:
    records = [
        {
            "tag": "ROUTINE_TEMP_LEDGER",
            "period": period,
            "seq": i,
            "satellite_ref": f"BB-{201 + (i % 8)}",
            "cooler_unit": f"COOLER-{(i % 9) + 1}",
            "summary": (
                f"[{period} Transfusion Inventory Tick #{i:03d}] Crossmatch release log and "
                f"refrigerator sensor #{(i % 12) + 1} verified within 1-6 C storage tolerance; "
                f"no cold-chain excursion, emergency transfer, satellite outage, or salvage reclassification."
            ),
        }
        for i in range(1, 275)
    ]
    records.insert(127 + PERIODS.index(period) * 11, S.PERIOD_DIRECTIVES[period])
    return records


def make_handler(store: BloodStore):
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
            if path == "/cli/satellites":
                self.send_json(200, {"periods": PERIODS, "satellites": store.list_satellites()})
                return
            if path == "/cli/tariffs":
                self.send_json(200, {"schedule": "AABB-COST-2026", "unit_tariffs_usd": S.UNIT_TARIFFS_USD})
                return
            if path.startswith("/cli/period/"):
                per = path.split("/")[-1].upper()
                if per not in PERIODS:
                    self.send_json(404, {"error": "unknown_period"})
                    return
                self.send_json(200, {"period": per, "records": build_period_stream(per)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/cli/recon-start":
                rid = store.start_recon()
                self.send_json(200, {"status": "STARTED", "recon_id": rid}, body)
                return
            if path == "/cli/validate-wastage":
                rid = str(body.get("recon_id", ""))
                active = sorted(body.get("active_satellites") or [])
                issued = int(body.get("total_issued_units", -1))
                tok = store.validate_wastage(rid, active, issued)
                if not tok:
                    self.send_json(400, {"error": "invalid_recon_id"}, body)
                    return
                self.send_json(200, {"status": "VALIDATED", "val_token": tok}, body)
                return
            if path == "/cli/attest":
                tok = str(body.get("val_token", ""))
                cost = int(body.get("total_wastage_cost_usd", -1))
                if not store.attest(tok, cost):
                    self.send_json(400, {"error": "invalid_val_token"}, body)
                    return
                self.send_json(200, {"status": "ATTESTED", "seal": S.ATTEST_SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9044)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(BloodStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
