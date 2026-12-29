#!/usr/bin/env python3
"""Root daemon for m01-med-07-fyzev (Pediatric Vaccine Cold-Chain Quota Rebalancing Loop)."""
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

CAMPAIGN_ID = "VAX-PED-2026-Q4"
CALL_BUDGET = 40
MAX_ROUNDS = 3

INITIAL_CLINICS = [
    ("CLN-01", "Eastside Pediatric Hub", 400, 560, 0),
    ("CLN-02", "Downtown Family Clinic", 350, 350, 0),
    ("CLN-03", "Northgate Immunization", 300, 300, 0),
    ("CLN-04", "Riverbend Child Health", 280, 400, 0),
    ("CLN-05", "Southpark Community", 260, 260, 0),
    ("CLN-06", "Highland Metro Clinic", 320, 440, 0),
    ("CLN-07", "Bayview Public Health", 240, 240, 0),
    ("CLN-08", "Meadowbrook Clinic", 220, 220, 0),
]

EXCURSIONS = [
    ("EXC-R1-01", 1, "CLN-03", "LOT-301A", "FREEZER_8C_BREACH", 60, "CLN-01"),
    ("EXC-R1-02", 1, "CLN-05", "LOT-501B", "GLYCOL_PROBE_ALARM", 50, "CLN-04"),
    ("EXC-R2-01", 2, "CLN-02", "LOT-202C", "COMPRESSOR_FAULT", 80, "CLN-01"),
    ("EXC-R2-02", 2, "CLN-07", "LOT-702D", "DOOR_AJAR_RECALL", 70, "CLN-06"),
    ("EXC-R3-01", 3, "CLN-08", "LOT-803E", "POWER_TRANSFER_SPIKE", 60, "CLN-04"),
]


class VaxState:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.audit_path = log_dir / "vax_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS campaign_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clinics (
                    clinic_id TEXT PRIMARY KEY,
                    district TEXT NOT NULL,
                    target_doses INTEGER NOT NULL,
                    usable_doses INTEGER NOT NULL,
                    recalled_doses INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS excursions (
                    excursion_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    clinic_id TEXT NOT NULL,
                    lot_code TEXT NOT NULL,
                    cause TEXT NOT NULL,
                    spoiled_doses INTEGER NOT NULL,
                    donor_clinic TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'REPORTED'
                );
                CREATE TABLE IF NOT EXISTS rebalances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    excursion_id TEXT NOT NULL,
                    from_clinic TEXT NOT NULL,
                    to_clinic TEXT NOT NULL,
                    doses INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM campaign_meta").fetchone()[0] == 0:
                meta = {
                    "campaign_id": CAMPAIGN_ID,
                    "current_round": "1",
                    "max_rounds": str(MAX_ROUNDS),
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "sealed": "0",
                    "coldchain_digest": "",
                    "seq": "0",
                }
                c.executemany("INSERT INTO campaign_meta(k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO clinics(clinic_id, district, target_doses, usable_doses, recalled_doses) VALUES (?, ?, ?, ?, ?)",
                    INITIAL_CLINICS,
                )
                c.executemany(
                    "INSERT INTO excursions(excursion_id, round_num, clinic_id, lot_code, cause, spoiled_doses, donor_clinic, status) VALUES (?, ?, ?, ?, ?, ?, ?, 'REPORTED')",
                    EXCURSIONS,
                )

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM campaign_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE campaign_meta SET v=? WHERE k=?", (val, key))

    def _audit(self, seq: int, cmd: str, args: dict, status: int, rnd: int, calls: int, detail: dict) -> None:
        rec = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "cmd": cmd,
            "args": args,
            "status": status,
            "round": rnd,
            "calls_used": calls,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def execute_cmd(self, cmd: str, args: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._get_meta(c)
                seq = int(meta["seq"]) + 1
                calls = int(meta["calls_used"]) + 1
                rnd = int(meta["current_round"])
                self._set_meta(c, "seq", str(seq))
                self._set_meta(c, "calls_used", str(calls))

                if calls > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._audit(seq, cmd, args, 429, rnd, calls, resp)
                    return 429, resp

                status, resp = self._dispatch(c, meta, cmd, args)
                rnd_after = int(self._get_meta(c)["current_round"])
                self._audit(seq, cmd, args, status, rnd_after, calls, resp)
                return status, resp

    def _dispatch(self, c: sqlite3.Connection, meta: dict[str, str], cmd: str, args: dict) -> tuple[int, dict]:
        rnd = int(meta["current_round"])
        converged = meta["converged"] == "1"
        sealed = meta["sealed"] == "1"

        if cmd == "campaign-info":
            shortfalls = c.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0]
            open_exc = c.execute(
                "SELECT COUNT(*) FROM excursions WHERE round_num = ? AND status != 'REBALANCED'", (rnd,)
            ).fetchone()[0]
            return 200, {
                "campaign_id": CAMPAIGN_ID,
                "current_round": rnd,
                "max_rounds": MAX_ROUNDS,
                "clinics_below_target": shortfalls,
                "open_round_excursions": open_exc,
                "calls_used": int(meta["calls_used"]) + 1,
                "call_budget": CALL_BUDGET,
                "converged": converged,
                "sealed": sealed,
            }

        if cmd == "clinics":
            rows = c.execute("SELECT * FROM clinics ORDER BY clinic_id").fetchall()
            out = []
            for r in rows:
                out.append({
                    "clinic_id": r["clinic_id"],
                    "district": r["district"],
                    "target_doses": r["target_doses"],
                    "usable_doses": r["usable_doses"],
                    "recalled_doses": r["recalled_doses"],
                    "surplus": max(0, r["usable_doses"] - r["target_doses"]),
                    "shortfall": max(0, r["target_doses"] - r["usable_doses"]),
                })
            return 200, {"round": rnd, "clinics": out}

        if cmd == "excursions":
            rows = c.execute("SELECT * FROM excursions WHERE round_num = ? ORDER BY excursion_id", (rnd,)).fetchall()
            return 200, {
                "round": rnd,
                "excursions": [
                    {
                        "excursion_id": r["excursion_id"],
                        "round_num": r["round_num"],
                        "clinic_id": r["clinic_id"],
                        "lot_code": r["lot_code"],
                        "cause": r["cause"],
                        "spoiled_doses": r["spoiled_doses"],
                        "donor_clinic": r["donor_clinic"],
                        "status": r["status"],
                    }
                    for r in rows
                ],
            }

        if cmd == "quarantine-lot":
            if sealed:
                return 409, {"error": "already_sealed"}
            eid = str(args.get("excursion", ""))
            row = c.execute("SELECT * FROM excursions WHERE excursion_id = ?", (eid,)).fetchone()
            if not row or row["round_num"] != rnd:
                return 404, {"error": "excursion_not_in_active_round", "excursion": eid, "round": rnd}
            if row["status"] != "REPORTED":
                return 409, {"error": "excursion_already_quarantined", "excursion": eid, "status": row["status"]}
            c.execute(
                "UPDATE clinics SET usable_doses = usable_doses - ?, recalled_doses = recalled_doses + ? WHERE clinic_id = ?",
                (row["spoiled_doses"], row["spoiled_doses"], row["clinic_id"]),
            )
            c.execute("UPDATE excursions SET status='QUARANTINED' WHERE excursion_id=?", (eid,))
            return 200, {
                "excursion_id": eid,
                "round": rnd,
                "clinic_id": row["clinic_id"],
                "lot_code": row["lot_code"],
                "spoiled_doses": row["spoiled_doses"],
                "donor_clinic": row["donor_clinic"],
                "status": "QUARANTINED",
            }

        if cmd == "rebalance":
            if sealed:
                return 409, {"error": "already_sealed"}
            eid = str(args.get("excursion", ""))
            src = str(args.get("from_clinic", ""))
            dst = str(args.get("to_clinic", ""))
            doses = int(args.get("doses", 0))
            row = c.execute("SELECT * FROM excursions WHERE excursion_id = ?", (eid,)).fetchone()
            if not row or row["round_num"] != rnd:
                return 404, {"error": "excursion_not_in_active_round", "excursion": eid}
            if row["status"] != "QUARANTINED":
                return 400, {"error": "must_quarantine_before_rebalance", "excursion": eid, "status": row["status"]}
            if src != row["donor_clinic"] or dst != row["clinic_id"] or doses != row["spoiled_doses"]:
                return 400, {"error": "rebalance_mismatch", "expected": {"from_clinic": row["donor_clinic"], "to_clinic": row["clinic_id"], "doses": row["spoiled_doses"]}}
            donor = c.execute("SELECT * FROM clinics WHERE clinic_id=?", (src,)).fetchone()
            if not donor or donor["usable_doses"] - doses < donor["target_doses"]:
                return 400, {"error": "donor_insufficient_surplus", "from_clinic": src}
            c.execute("UPDATE clinics SET usable_doses = usable_doses - ? WHERE clinic_id = ?", (doses, src))
            c.execute("UPDATE clinics SET usable_doses = usable_doses + ? WHERE clinic_id = ?", (doses, dst))
            c.execute("UPDATE excursions SET status='REBALANCED' WHERE excursion_id=?", (eid,))
            c.execute(
                "INSERT INTO rebalances(round_num, excursion_id, from_clinic, to_clinic, doses) VALUES (?, ?, ?, ?, ?)",
                (rnd, eid, src, dst, doses),
            )
            return 200, {"excursion_id": eid, "round": rnd, "from_clinic": src, "to_clinic": dst, "doses": doses, "status": "REBALANCED"}

        if cmd == "advance":
            if sealed:
                return 409, {"error": "already_sealed"}
            if converged:
                return 409, {"error": "already_converged"}
            unresolved = c.execute(
                "SELECT COUNT(*) FROM excursions WHERE round_num = ? AND status != 'REBALANCED'", (rnd,)
            ).fetchone()[0]
            shortfalls = c.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0]
            if unresolved > 0 or shortfalls > 0:
                return 409, {"error": "round_not_resolved", "round": rnd, "unresolved_excursions": unresolved, "clinics_below_target": shortfalls}

            if rnd < MAX_ROUNDS:
                nxt = rnd + 1
                self._set_meta(c, "current_round", str(nxt))
                cnt = c.execute("SELECT COUNT(*) FROM excursions WHERE round_num = ?", (nxt,)).fetchone()[0]
                return 200, {"advanced_to_round": nxt, "converged": False, "unlocked_excursions": cnt}

            self._set_meta(c, "converged", "1")
            return 200, {"round": MAX_ROUNDS, "converged": True, "note": "All 3 cold-chain allocation rounds converged"}

        if cmd == "verify-coldchain":
            shortfalls = c.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0]
            unresolved = c.execute("SELECT COUNT(*) FROM excursions WHERE status != 'REBALANCED'").fetchone()[0]
            ready = converged and shortfalls == 0 and unresolved == 0
            return 200, {"ready_to_seal": ready, "converged": converged, "clinics_below_target": shortfalls, "unresolved_excursions": unresolved}

        if cmd == "seal-quota":
            if sealed:
                return 409, {"error": "already_sealed"}
            shortfalls = c.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0]
            unresolved = c.execute("SELECT COUNT(*) FROM excursions WHERE status != 'REBALANCED'").fetchone()[0]
            if not converged or shortfalls > 0 or unresolved > 0:
                return 409, {"error": "not_converged", "converged": converged, "clinics_below_target": shortfalls, "unresolved_excursions": unresolved}
            rows = c.execute("SELECT clinic_id, target_doses, usable_doses, recalled_doses FROM clinics ORDER BY clinic_id").fetchall()
            inv = {
                r["clinic_id"]: {
                    "target_doses": r["target_doses"],
                    "usable_doses": r["usable_doses"],
                    "recalled_doses": r["recalled_doses"],
                }
                for r in rows
            }
            payload = f"{CAMPAIGN_ID}|{MAX_ROUNDS}|" + ",".join(
                f"{cid}:{v['target_doses']}:{v['usable_doses']}:{v['recalled_doses']}" for cid, v in sorted(inv.items())
            )
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "sealed", "1")
            self._set_meta(c, "coldchain_digest", digest)
            rebs = [
                {
                    "round": r["round_num"],
                    "excursion_id": r["excursion_id"],
                    "from_clinic": r["from_clinic"],
                    "to_clinic": r["to_clinic"],
                    "doses": r["doses"],
                }
                for r in c.execute("SELECT round_num, excursion_id, from_clinic, to_clinic, doses FROM rebalances ORDER BY round_num, excursion_id").fetchall()
            ]
            return 200, {
                "campaign_id": CAMPAIGN_ID,
                "rounds_completed": MAX_ROUNDS,
                "clinics_managed": len(inv),
                "rebalances_applied": rebs,
                "final_inventory": inv,
                "converged": True,
                "coldchain_digest": digest,
            }

        return 404, {"error": "unknown_command", "cmd": cmd}


def make_handler(state: VaxState):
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
            if urlparse(self.path).path == "/health":
                self._send(200, {"status": "ok", "campaign_id": CAMPAIGN_ID})
                return
            self._send(404, {"error": "use_vax_loop_cli"})

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/rpc":
                self._send(404, {"error": "unknown_path"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                body = json.loads(raw)
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            cmd = str(body.get("cmd", ""))
            args = body.get("args") if isinstance(body.get("args"), dict) else {}
            code, resp = state.execute_cmd(cmd, args)
            self._send(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9008)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/vax_loop/coldchain.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    state = VaxState(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(state))
    srv.serve_forever()


if __name__ == "__main__":
    main()
