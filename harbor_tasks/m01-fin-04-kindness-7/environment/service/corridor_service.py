#!/usr/bin/env python3
"""Interbank Liquidity Corridor Quota Convergence service (m01-fin-04-kindness-7)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CORRIDOR_ID = "IBLC-2026-W09"
MAX_WAVES = 3
CALL_BUDGET = 40
WAVE_CEILINGS = {1: 450, 2: 460, 3: 475}

INITIAL_BANKS = [
    ("RB-01", "Cantonal Reserve Bank", 1, 120, 120),
    ("RB-02", "Hanseatic Clearing Bank", 1, 100, 100),
    ("RB-03", "Danube Regional Treasury", 2, 90, 90),
    ("RB-04", "Loire Commercial Clearing", 2, 85, 85),
    ("RB-05", "Tiber Liquidity Bank", 2, 75, 75),
    ("RB-06", "Vistula Interbank Trust", 3, 70, 70),
    ("RB-07", "Tagus Regional Bank", 3, 65, 65),
    ("RB-08", "Severn Settlement Bank", 3, 55, 55),
]

RECALL_SCHEDULE = [
    ("RC-W2-01", 2, "RB-01", "CAP_RECALL", 80, "Central liquidity recall lowers RB-01 hard cap to 80M"),
    ("RC-W2-02", 2, "RB-06", "TIER_PROMOTION", 1, "RB-06 promoted to priority tier 1 for sovereign payroll clearing"),
    ("RC-W3-01", 3, "RB-03", "CAP_RECALL", 50, "Cross-border collateral recall lowers RB-03 hard cap to 50M"),
    ("RC-W3-02", 3, "RB-07", "TIER_PROMOTION", 2, "RB-07 promoted to priority tier 2 for regional RTGS settlement"),
]


class CorridorEngine:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "corridor_audit.jsonl"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS corridor_state (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS regional_banks (
                    bank_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    priority_tier INTEGER NOT NULL,
                    requested_quota_m INTEGER NOT NULL,
                    hard_cap_m INTEGER NOT NULL,
                    allocated_m INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS recall_notices (
                    notice_id TEXT PRIMARY KEY,
                    unlock_wave INTEGER NOT NULL,
                    bank_id TEXT NOT NULL,
                    adjustment_type TEXT NOT NULL,
                    new_value INTEGER NOT NULL,
                    rationale TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_quotas (
                    wave_num INTEGER PRIMARY KEY,
                    quotas_json TEXT NOT NULL,
                    ceiling_m INTEGER NOT NULL,
                    residual_cap_m INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM corridor_state").fetchone()[0] == 0:
                defaults = {
                    "corridor_id": CORRIDOR_ID,
                    "current_wave": "1",
                    "wave_ceiling_m": str(WAVE_CEILINGS[1]),
                    "residual_cap_m": str(WAVE_CEILINGS[1]),
                    "converged": "0",
                    "sealed": "0",
                    "corridor_seal_digest": "",
                    "call_count": "0",
                    "budget_exceeded": "0",
                    "seq": "0",
                }
                c.executemany("INSERT INTO corridor_state(k, v) VALUES (?, ?)", defaults.items())
                c.executemany(
                    "INSERT INTO regional_banks(bank_id, name, priority_tier, requested_quota_m, hard_cap_m, allocated_m) VALUES (?, ?, ?, ?, ?, 0)",
                    INITIAL_BANKS,
                )
                c.executemany(
                    "INSERT INTO recall_notices(notice_id, unlock_wave, bank_id, adjustment_type, new_value, rationale) VALUES (?, ?, ?, ?, ?, ?)",
                    RECALL_SCHEDULE,
                )

    def _get_state(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM corridor_state").fetchall()}

    def _set_state(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE corridor_state SET v = ? WHERE k = ?", (val, key))

    def _log(self, seq: int, method: str, path: str, status: int, wb: int, wa: int, req: dict, resp: dict, used: int) -> None:
        entry = {
            "seq": seq,
            "method": method,
            "path": path,
            "status": status,
            "wave_before": wb,
            "wave_after": wa,
            "budget_used": used,
            "req": req,
            "resp_summary": {
                k: resp.get(k)
                for k in ("wave", "wave_ceiling_m", "residual_cap_m", "converged", "sealed", "corridor_seal_digest", "error", "unlocked_count")
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _expected_quotas(self, c: sqlite3.Connection, ceiling_m: int) -> dict[str, int]:
        rows = c.execute(
            "SELECT bank_id, priority_tier, requested_quota_m, hard_cap_m FROM regional_banks ORDER BY priority_tier ASC, bank_id ASC"
        ).fetchall()
        rem = ceiling_m
        out: dict[str, int] = {}
        for r in rows:
            eff = min(int(r["requested_quota_m"]), int(r["hard_cap_m"]))
            alloc = min(rem, eff)
            out[r["bank_id"]] = alloc
            rem -= alloc
        return out

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                st = self._get_state(c)
                wb = int(st["current_wave"])
                seq = int(st["seq"]) + 1
                used = int(st["call_count"]) + 1
                self._set_state(c, "seq", str(seq))
                self._set_state(c, "call_count", str(used))

                if used > CALL_BUDGET:
                    self._set_state(c, "budget_exceeded", "1")
                    resp = {"error": "budget_exceeded", "call_budget": CALL_BUDGET, "budget_used": used}
                    self._log(seq, method, path, 429, wb, wb, body, resp, used)
                    return 429, resp

                code, resp = self._dispatch(c, st, method, path, body)
                wa = int(self._get_state(c)["current_wave"])
                self._log(seq, method, path, code, wb, wa, body, resp, used)
                return code, resp

    def _dispatch(self, c: sqlite3.Connection, st: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        cur_wave = int(st["current_wave"])
        ceiling = int(st["wave_ceiling_m"])
        converged = st["converged"] == "1"
        sealed = st["sealed"] == "1"

        if method == "GET" and path == "/api/corridor/config":
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "max_waves": MAX_WAVES,
                "call_budget": CALL_BUDGET,
                "current_wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "converged": converged,
                "sealed": sealed,
            }

        if method == "GET" and path == "/api/corridor/banks":
            banks = [
                dict(r)
                for r in c.execute(
                    "SELECT bank_id, name, priority_tier, requested_quota_m, hard_cap_m, allocated_m FROM regional_banks ORDER BY bank_id ASC"
                ).fetchall()
            ]
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "converged": converged,
                "sealed": sealed,
                "banks": banks,
            }

        if method == "GET" and path == "/api/corridor/recalls":
            notices = [
                dict(r)
                for r in c.execute(
                    "SELECT notice_id, unlock_wave, bank_id, adjustment_type, new_value, rationale FROM recall_notices WHERE unlock_wave <= ? ORDER BY unlock_wave ASC, notice_id ASC",
                    (cur_wave,),
                ).fetchall()
            ]
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "unlocked_count": len(notices),
                "recalls": notices,
            }

        if method == "POST" and path == "/api/corridor/quotas":
            if sealed:
                return 409, {"error": "corridor_already_sealed"}
            req_wave = body.get("wave")
            quotas = body.get("quotas_m")
            if req_wave != cur_wave:
                return 409, {"error": "wave_mismatch", "expected_wave": cur_wave, "got_wave": req_wave}
            if not isinstance(quotas, dict):
                return 400, {"error": "invalid_quotas_payload"}
            banks = {r["bank_id"]: dict(r) for r in c.execute("SELECT * FROM regional_banks").fetchall()}
            if set(quotas.keys()) != set(banks.keys()):
                return 400, {"error": "bank_set_mismatch"}
            clean: dict[str, int] = {}
            total = 0
            for bid, val in quotas.items():
                if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                    return 400, {"error": f"invalid_quota:{bid}"}
                eff = min(int(banks[bid]["requested_quota_m"]), int(banks[bid]["hard_cap_m"]))
                if val > eff:
                    return 422, {"error": f"exceeds_effective_demand:{bid}", "max_allowed": eff, "submitted": val}
                clean[bid] = val
                total += val
            residual = ceiling - total
            if residual != 0:
                return 422, {"error": "nonzero_residual_cap", "wave_ceiling_m": ceiling, "residual_cap_m": residual}
            for bid, val in clean.items():
                c.execute("UPDATE regional_banks SET allocated_m = ? WHERE bank_id = ?", (val, bid))
            c.execute(
                "INSERT OR REPLACE INTO wave_quotas(wave_num, quotas_json, ceiling_m, residual_cap_m) VALUES (?, ?, ?, ?)",
                (cur_wave, json.dumps(clean, sort_keys=True), ceiling, residual),
            )
            self._set_state(c, "residual_cap_m", str(residual))
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "residual_cap_m": residual,
                "status": "WAVE_QUOTAS_RECORDED",
            }

        if method == "POST" and path == "/api/corridor/waves/advance":
            if sealed:
                return 409, {"error": "corridor_already_sealed"}
            if converged:
                return 200, {"corridor_id": CORRIDOR_ID, "wave": cur_wave, "residual_cap_m": 0, "converged": True}
            rec = c.execute("SELECT quotas_json FROM wave_quotas WHERE wave_num = ?", (cur_wave,)).fetchone()
            if rec is None:
                return 409, {"error": "wave_quotas_not_submitted", "wave": cur_wave}
            submitted = json.loads(rec["quotas_json"])
            expected = self._expected_quotas(c, ceiling)
            if submitted != expected:
                return 422, {"error": "tier_priority_violation", "wave": cur_wave}

            if cur_wave < MAX_WAVES:
                nxt = cur_wave + 1
                new_ceil = WAVE_CEILINGS[nxt]
                self._set_state(c, "current_wave", str(nxt))
                self._set_state(c, "wave_ceiling_m", str(new_ceil))
                self._set_state(c, "residual_cap_m", str(new_ceil))
                notices = c.execute(
                    "SELECT bank_id, adjustment_type, new_value FROM recall_notices WHERE unlock_wave = ?",
                    (nxt,),
                ).fetchall()
                for n in notices:
                    if n["adjustment_type"] == "CAP_RECALL":
                        c.execute("UPDATE regional_banks SET hard_cap_m = ? WHERE bank_id = ?", (int(n["new_value"]), n["bank_id"]))
                    elif n["adjustment_type"] == "TIER_PROMOTION":
                        c.execute("UPDATE regional_banks SET priority_tier = ? WHERE bank_id = ?", (int(n["new_value"]), n["bank_id"]))
                return 200, {
                    "corridor_id": CORRIDOR_ID,
                    "wave": nxt,
                    "wave_ceiling_m": new_ceil,
                    "residual_cap_m": new_ceil,
                    "converged": False,
                    "unlocked_count": len(notices),
                }

            self._set_state(c, "converged", "1")
            self._set_state(c, "residual_cap_m", "0")
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "residual_cap_m": 0,
                "converged": True,
                "unlocked_count": 0,
            }

        if method == "POST" and path == "/api/corridor/seal":
            if not converged:
                return 409, {"error": "cannot_seal_before_convergence", "wave": cur_wave, "converged": False}
            rows = c.execute("SELECT bank_id, allocated_m FROM regional_banks ORDER BY bank_id ASC").fetchall()
            final_quotas = {r["bank_id"]: int(r["allocated_m"]) for r in rows}
            recalled = sorted(
                r["bank_id"]
                for r in c.execute("SELECT bank_id FROM recall_notices WHERE adjustment_type = 'CAP_RECALL'").fetchall()
            )
            promoted = sorted(
                r["bank_id"]
                for r in c.execute("SELECT bank_id FROM recall_notices WHERE adjustment_type = 'TIER_PROMOTION'").fetchall()
            )
            payload = (
                f"{CORRIDOR_ID}|{ceiling}|0|{','.join(recalled)}|{','.join(promoted)}|"
                f"{json.dumps(final_quotas, sort_keys=True)}"
            )
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_state(c, "sealed", "1")
            self._set_state(c, "corridor_seal_digest", digest)
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "waves_settled": MAX_WAVES,
                "final_ceiling_m": ceiling,
                "residual_cap_m": 0,
                "recalled_banks": recalled,
                "promoted_banks": promoted,
                "final_quotas_m": final_quotas,
                "converged": True,
                "sealed": True,
                "corridor_seal_digest": digest,
            }

        return 404, {"error": "not_found", "path": path}


def make_handler(engine: CorridorEngine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "service": "corridor_loop"})
                return
            code, obj = engine.handle("GET", self.path.split("?", 1)[0], {})
            self._send(code, obj)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception:
                body = {}
            code, obj = engine.handle("POST", self.path.split("?", 1)[0], body)
            self._send(code, obj)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9003)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/corridor_loop/corridor.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    engine = CorridorEngine(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    srv.serve_forever()


if __name__ == "__main__":
    main()
