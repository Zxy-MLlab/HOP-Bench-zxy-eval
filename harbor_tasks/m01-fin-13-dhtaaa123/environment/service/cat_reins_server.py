#!/usr/bin/env python3
"""HTTP+SQLite catastrophe reinsurance settlement server for m01-fin-13-dhtaaa123."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

EVENT_ID = "CAT-2026-ATL-13"
TARGET_CEDED_USD = 160_000_000
CALL_BUDGET = 40

INITIAL_TREATIES = [
    ("TRT-A1", "Bermuda Cat Re", "L1_PRIMARY", 25_000_000, 30_000_000),
    ("TRT-A2", "Zurich Alpine Re", "L1_PRIMARY", 20_000_000, 26_000_000),
    ("TRT-B1", "Lloyds Syndicate 4120", "L2_EXCESS", 22_000_000, 28_000_000),
    ("TRT-B2", "Hannover Tempest AG", "L2_EXCESS", 18_000_000, 24_000_000),
    ("TRT-C1", "Tokio Marine Cat", "L3_UPPER", 20_000_000, 26_000_000),
    ("TRT-C2", "Arch Atlantic Re", "L3_UPPER", 20_000_000, 27_000_000),
    ("TRT-D1", "Everest Retrocession", "L4_TOP", 18_000_000, 25_000_000),
    ("TRT-D2", "Renaissance Storm Re", "L4_TOP", 17_000_000, 24_000_000),
]

GATED_WAVES = {
    1: {
        "clawbacks": [
            ("TRT-A1", 4_000_000, "SUBROGATION_RECOVERY_CLAWBACK"),
            ("TRT-B2", 2_000_000, "DEDUCTIBLE_DISPUTE_ADJUSTMENT"),
        ],
        "topup_plan": [
            {"treaty_id": "TRT-A2", "amount_usd": 4_000_000},
            {"treaty_id": "TRT-B1", "amount_usd": 2_000_000},
        ],
    },
    2: {
        "clawbacks": [
            ("TRT-C1", 3_000_000, "LATE_ADJUSTER_SURVEY_CLAWBACK"),
            ("TRT-D2", 2_000_000, "COINSURANCE_RECALC_CLAWBACK"),
        ],
        "topup_plan": [
            {"treaty_id": "TRT-C2", "amount_usd": 3_000_000},
            {"treaty_id": "TRT-D1", "amount_usd": 2_000_000},
        ],
    },
    3: {
        "clawbacks": [
            ("TRT-B1", 2_000_000, "FINAL_SALVAGE_OFFSET_CLAWBACK"),
        ],
        "topup_plan": [
            {"treaty_id": "TRT-D1", "amount_usd": 2_000_000},
        ],
    },
}


class CatReinsStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.log_dir / "cat_reins_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS program_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS treaties (
                    treaty_id TEXT PRIMARY KEY,
                    reinsurer TEXT NOT NULL,
                    layer_band TEXT NOT NULL,
                    initial_ceded_usd INTEGER NOT NULL,
                    ceded_usd INTEGER NOT NULL,
                    max_limit_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_clawbacks (
                    wave_num INTEGER NOT NULL,
                    treaty_id TEXT NOT NULL,
                    clawback_usd INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (wave_num, treaty_id)
                );
                CREATE TABLE IF NOT EXISTS layer_topups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave_num INTEGER NOT NULL,
                    treaty_id TEXT NOT NULL,
                    amount_usd INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM program_meta").fetchone()[0] == 0:
                meta = {
                    "event_id": EVENT_ID,
                    "target_ceded_usd": str(TARGET_CEDED_USD),
                    "current_wave": "1",
                    "converged": "0",
                    "closed": "0",
                    "settlement_digest": "",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                }
                c.executemany("INSERT INTO program_meta (k, v) VALUES (?, ?)", meta.items())
                c.executemany(
                    "INSERT INTO treaties (treaty_id, reinsurer, layer_band, initial_ceded_usd, ceded_usd, max_limit_usd) VALUES (?, ?, ?, ?, ?, ?)",
                    [(tid, name, band, init_c, init_c, lim) for tid, name, band, init_c, lim in INITIAL_TREATIES],
                )
                for tid, amt, reason in GATED_WAVES[1]["clawbacks"]:
                    c.execute(
                        "INSERT INTO wave_clawbacks (wave_num, treaty_id, clawback_usd, reason, status) VALUES (1, ?, ?, ?, 'PENDING')",
                        (tid, amt, reason),
                    )
                c.commit()

    def _meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM program_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, k: str, v: str) -> None:
        c.execute("INSERT OR REPLACE INTO program_meta (k, v) VALUES (?, ?)", (k, v))

    def _log(self, method: str, path: str, req: dict, status: int, wave: int, converged: bool, calls_used: int, resp: dict) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "method": method,
            "path": path,
            "req": req,
            "status": status,
            "wave": wave,
            "converged": converged,
            "calls_used": calls_used,
            "resp": resp,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def dispatch(self, method: str, raw_path: str, req: dict) -> tuple[int, dict]:
        path = urlparse(raw_path).path.rstrip("/") or "/"
        with self.lock:
            with self._conn() as c:
                meta = self._meta(c)
                calls_used = int(meta["calls_used"]) + 1
                self._set_meta(c, "calls_used", str(calls_used))
                wave = int(meta["current_wave"])
                converged = meta["converged"] == "1"

                if calls_used > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    c.commit()
                    body = {"error": "call_budget_exceeded", "calls_used": calls_used, "call_budget": CALL_BUDGET}
                    self._log(method, path, req, 429, wave, converged, calls_used, body)
                    return 429, body

                total_ceded = int(c.execute("SELECT SUM(ceded_usd) FROM treaties").fetchone()[0])
                gap = TARGET_CEDED_USD - total_ceded
                pending = int(
                    c.execute(
                        "SELECT COUNT(*) FROM wave_clawbacks WHERE wave_num=? AND status='PENDING'",
                        (wave,),
                    ).fetchone()[0]
                )

                parts = [p for p in path.split("/") if p]
                if method == "GET" and path == "/api/v1/program":
                    status, body = 200, {
                        "event_id": EVENT_ID,
                        "target_ceded_usd": TARGET_CEDED_USD,
                        "current_ceded_usd": total_ceded,
                        "residual_gap_usd": gap,
                        "current_wave": wave,
                        "pending_clawbacks": pending,
                        "converged": converged,
                        "closed": meta["closed"] == "1",
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                    }
                elif method == "GET" and path == "/api/v1/treaties":
                    rows = c.execute("SELECT * FROM treaties ORDER BY treaty_id").fetchall()
                    status, body = 200, {
                        "current_wave": wave,
                        "treaties": [
                            {
                                "treaty_id": r["treaty_id"],
                                "reinsurer": r["reinsurer"],
                                "layer_band": r["layer_band"],
                                "ceded_usd": r["ceded_usd"],
                                "max_limit_usd": r["max_limit_usd"],
                                "available_limit_usd": r["max_limit_usd"] - r["ceded_usd"],
                            }
                            for r in rows
                        ],
                    }
                elif method == "GET" and path == "/api/v1/adjustments":
                    rows = c.execute(
                        "SELECT wave_num, treaty_id, clawback_usd, reason, status FROM wave_clawbacks WHERE wave_num=? ORDER BY treaty_id",
                        (wave,),
                    ).fetchall()
                    status, body = 200, {
                        "wave": wave,
                        "converged": converged,
                        "residual_gap_usd": gap,
                        "clawbacks": [dict(r) for r in rows],
                        "topup_plan": [] if converged else GATED_WAVES[wave]["topup_plan"],
                    }
                elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "treaties"] and parts[4] == "clawback":
                    tid = parts[3]
                    ev = c.execute(
                        "SELECT * FROM wave_clawbacks WHERE wave_num=? AND treaty_id=?",
                        (wave, tid),
                    ).fetchone()
                    if not ev:
                        status, body = 400, {"error": "no_clawback_in_wave", "wave": wave, "treaty_id": tid}
                    elif ev["status"] == "APPLIED":
                        status, body = 409, {"error": "already_applied", "wave": wave, "treaty_id": tid}
                    else:
                        c.execute("UPDATE treaties SET ceded_usd = ceded_usd - ? WHERE treaty_id=?", (ev["clawback_usd"], tid))
                        c.execute("UPDATE wave_clawbacks SET status='APPLIED' WHERE wave_num=? AND treaty_id=?", (wave, tid))
                        new_ceded = int(c.execute("SELECT ceded_usd FROM treaties WHERE treaty_id=?", (tid,)).fetchone()[0])
                        new_tot = int(c.execute("SELECT SUM(ceded_usd) FROM treaties").fetchone()[0])
                        status, body = 200, {
                            "wave": wave,
                            "treaty_id": tid,
                            "clawback_usd": ev["clawback_usd"],
                            "new_ceded_usd": new_ceded,
                            "residual_gap_usd": TARGET_CEDED_USD - new_tot,
                        }
                elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "treaties"] and parts[4] == "topup":
                    tid = parts[3]
                    try:
                        amt = int(req.get("amount_usd", 0))
                    except (TypeError, ValueError):
                        amt = 0
                    row = c.execute("SELECT * FROM treaties WHERE treaty_id=?", (tid,)).fetchone()
                    if converged:
                        status, body = 409, {"error": "already_converged"}
                    elif not row or amt <= 0:
                        status, body = 400, {"error": "invalid_treaty_or_amount", "treaty_id": tid, "amount_usd": amt}
                    elif amt > gap:
                        status, body = 400, {"error": "exceeds_residual_gap", "residual_gap_usd": gap, "requested_usd": amt}
                    elif row["ceded_usd"] + amt > row["max_limit_usd"]:
                        status, body = 400, {"error": "exceeds_treaty_limit", "treaty_id": tid, "available_limit_usd": row["max_limit_usd"] - row["ceded_usd"]}
                    else:
                        c.execute("UPDATE treaties SET ceded_usd = ceded_usd + ? WHERE treaty_id=?", (amt, tid))
                        c.execute("INSERT INTO layer_topups (wave_num, treaty_id, amount_usd) VALUES (?, ?, ?)", (wave, tid, amt))
                        new_tot = int(c.execute("SELECT SUM(ceded_usd) FROM treaties").fetchone()[0])
                        status, body = 200, {
                            "wave": wave,
                            "treaty_id": tid,
                            "topup_usd": amt,
                            "new_ceded_usd": row["ceded_usd"] + amt,
                            "residual_gap_usd": TARGET_CEDED_USD - new_tot,
                        }
                elif method == "POST" and path == "/api/v1/waves/advance":
                    if converged:
                        status, body = 409, {"error": "already_converged", "wave": wave, "converged": True}
                    elif pending > 0:
                        status, body = 400, {"error": "pending_clawbacks_remaining", "pending_clawbacks": pending}
                    elif gap != 0:
                        status, body = 400, {"error": "residual_gap_nonzero", "residual_gap_usd": gap}
                    elif wave < 3:
                        nxt = wave + 1
                        self._set_meta(c, "current_wave", str(nxt))
                        for tid, amt, reason in GATED_WAVES[nxt]["clawbacks"]:
                            c.execute(
                                "INSERT INTO wave_clawbacks (wave_num, treaty_id, clawback_usd, reason, status) VALUES (?, ?, ?, ?, 'PENDING')",
                                (nxt, tid, amt, reason),
                            )
                        wave = nxt
                        status, body = 200, {
                            "advanced_to_wave": nxt,
                            "converged": False,
                            "new_pending_clawbacks": len(GATED_WAVES[nxt]["clawbacks"]),
                        }
                    else:
                        self._set_meta(c, "converged", "1")
                        converged = True
                        status, body = 200, {
                            "wave": wave,
                            "converged": True,
                            "residual_gap_usd": 0,
                        }
                elif method == "GET" and path == "/api/v1/convergence/check":
                    b_ok = calls_used <= CALL_BUDGET and meta["budget_exceeded"] == "0"
                    status, body = 200, {
                        "event_id": EVENT_ID,
                        "waves_settled": wave,
                        "converged": converged,
                        "residual_gap_usd": gap,
                        "pending_clawbacks": pending,
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                        "budget_ok": b_ok,
                        "ready_to_close": bool(converged and gap == 0 and pending == 0 and b_ok),
                    }
                elif method == "POST" and path == "/api/v1/settlement/close":
                    if not converged or gap != 0 or pending != 0:
                        status, body = 400, {"error": "not_converged", "converged": converged, "residual_gap_usd": gap}
                    else:
                        rows = c.execute("SELECT treaty_id, ceded_usd FROM treaties ORDER BY treaty_id").fetchall()
                        final_map = {r["treaty_id"]: int(r["ceded_usd"]) for r in rows}
                        cb_rows = c.execute(
                            "SELECT wave_num, treaty_id, clawback_usd FROM wave_clawbacks WHERE status='APPLIED' ORDER BY wave_num, treaty_id"
                        ).fetchall()
                        payload = f"{EVENT_ID}|{wave}|{total_ceded}|{','.join(f'{k}:{v}' for k, v in sorted(final_map.items()))}"
                        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                        self._set_meta(c, "closed", "1")
                        self._set_meta(c, "settlement_digest", digest)
                        status, body = 200, {
                            "event_id": EVENT_ID,
                            "waves_settled": wave,
                            "target_ceded_usd": TARGET_CEDED_USD,
                            "final_ceded_usd": total_ceded,
                            "applied_clawbacks": [
                                {"wave": r["wave_num"], "treaty_id": r["treaty_id"], "clawback_usd": r["clawback_usd"]}
                                for r in cb_rows
                            ],
                            "treaty_final_ceded_usd": final_map,
                            "converged": True,
                            "settlement_digest": digest,
                        }
                else:
                    status, body = 404, {"error": "not_found", "path": path}

                c.commit()
                self._log(method, path, req, status, wave, converged, calls_used, body)
                return status, body


def make_handler(store: CatReinsStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, data: dict) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "event_id": EVENT_ID})
                return
            code, body = store.dispatch("GET", self.path, {})
            self._send(code, body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            code, body = store.dispatch("POST", self.path, req)
            self._send(code, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9005)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/cat_reins/reinsurance.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = CatReinsStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
