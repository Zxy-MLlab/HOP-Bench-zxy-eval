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
CALL_BUDGET = 24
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



# --- HOP-Bench M01 Native Host Gate Helper ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM campaign_meta WHERE k = ?", ("current_round",)).fetchone()
            return int(_row[0]) if _row else 1
    except Exception:
        return 1

def _hop_gate_block(db_path: Path):
    import os as _os
    gdir = Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    if not (gdir / "hold_stage2").exists() and not (gdir / "hold_stage3").exists():
        return None
    cur = _hop_current_stage(db_path)
    if cur == 2 and (gdir / "hold_stage2").exists():
        return 425, {"error": "stage2_awaiting_desk_handoff", "stage": 2, "awaiting_next_turn": True}
    if cur >= 3 and (gdir / "hold_stage3").exists():
        return 425, {"error": "stage3_awaiting_desk_handoff", "stage": 3, "awaiting_next_turn": True}
    return None


# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/vax/cold-tickets) ---
_HOP_QPATH = '/api/vax/cold-tickets'
_HOP_Q_TKS = [
    ('CLD-W2-LOT', 1, "hold_stage2", "NORMAL_2STEP"),
    ('CLD-W1-SHIP', 1, "", "STALL_REROUTE"),
    ('CLD-W2-ERR', 2, "hold_stage2", "POISON_503"),
    ('CLD-W3-REL', 3, "hold_stage3", "NORMAL_2STEP"),
]
_HOP_Q_ADV_PATHS = []
_HOP_Q_FIN_PATHS = []
_HOP_Q_RPC_ADV = ['advance']
_HOP_Q_RPC_FIN = ['finalize', 'seal', 'close']
_HOP_Q_BUDGET = 26

class _HopAsyncQueue:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY, visible_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            if c.execute("SELECT COUNT(*) FROM hop_async_tickets").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, visible_stage, gate_file, mode, status) VALUES (?, ?, ?, ?, 'QUEUED')",
                    _HOP_Q_TKS,
                )
                c.executemany("INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)", [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")])

    def _gate_exists(self, gf: str) -> bool:
        import os as _os
        return bool(gf) and (Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()

    def _log(self, seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {"seq": seq, "method": method, "path": path, "status": status, "calls": calls,
                "resp": {k: resp.get(k) for k in ("ticket_id", "status", "final", "rerouted", "error", "attempts") if k in resp}}
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def stage_prereq_error(self, kind: str, cur_stage: int) -> tuple[int, dict] | None:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            st_map = {r["ticket_id"]: r["status"] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
            if kind == "advance" and cur_stage == 1 and st_map.get('CLD-W1-SHIP') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'CLD-W1-SHIP', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('CLD-W2-LOT') != "SETTLED" or st_map.get('CLD-W2-ERR') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('CLD-W1-SHIP') != "SETTLED" or st_map.get('CLD-W2-LOT') != "SETTLED" or st_map.get('CLD-W2-ERR') != "QUARANTINED" or st_map.get('CLD-W3-REL') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'CLD-W3-REL', "queue": _HOP_QPATH}
        return None

    def handle(self, method: str, path: str, cur_stage: int) -> tuple[int, dict, int]:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()[0]) + 1
            calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > _HOP_Q_BUDGET:
                c.execute("UPDATE hop_async_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {"error": "async_queue_budget_exceeded", "budget": _HOP_Q_BUDGET, "calls": calls}
                self._log(seq, method, path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, cur_stage)
            self._log(seq, method, path, st, resp, calls)
            return st, resp, max(0, _HOP_Q_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, cur_stage: int) -> tuple[int, dict]:
        if method == "GET" and path == _HOP_QPATH:
            rows = [{"ticket_id": r["ticket_id"], "status": r["status"], "rerouted": bool(r["rerouted"])}
                    for r in c.execute("SELECT ticket_id, status, rerouted FROM hop_async_tickets WHERE visible_stage <= ? ORDER BY rowid ASC", (cur_stage,)).fetchall()]
            return 200, {"stage": cur_stage, "tickets": rows, "queue_budget": _HOP_Q_BUDGET}
        rel = path[len(_HOP_QPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, act = rel
        tk = c.execute("SELECT * FROM hop_async_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["visible_stage"]) > cur_stage:
            return 404, {"error": "unknown_ticket", "ticket_id": tid}
        if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
            return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
        if tid == 'CLD-W2-LOT' and cur_stage < 2:
            return 409, {"error": "stage2_not_yet_active", "ticket_id": tid}
        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "status": tk["status"]}
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                return 503, {"error": "downstream_gateway_unavailable", "ticket_id": tid, "attempts": fc}
            c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING"}
        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "worker_lane_stalled"}], "final": False}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
            if polls == 1:
                return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}
        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
            c.execute("UPDATE hop_async_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}
        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503":
                return 400, {"error": "ticket_not_poison", "ticket_id": tid}
            if int(tk["fail_count"]) < 3:
                return 409, {"error": "insufficient_failure_retries", "ticket_id": tid, "attempts": int(tk["fail_count"])}
            c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "QUARANTINED"}
        return 404, {"error": "not_found", "path": path}

def _hop_wrap_handler(base_cls, db_path: Path, log_dir: Path | None = None):
    _q = _HopAsyncQueue(db_path, log_dir or Path("/var/log/hop"))
    class GatedHandler(base_cls):
        def _send_hop_json(self, code: int, obj: dict, rem: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if rem is not None:
                self.send_header("X-Async-Queue-Remaining", str(rem))
            self.end_headers()
            self.wfile.write(raw)

        def _hop_check(self, method: str) -> bool:
            p = self.path.split("?", 1)[0]
            if p == "/health":
                return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                self._send_hop_json(blk[0], blk[1])
                return True
            if p == _HOP_QPATH or p.startswith(_HOP_QPATH + "/"):
                cur = _hop_current_stage(db_path)
                # Read and discard body if POST
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                code, obj, rem = _q.handle(method, p, cur)
                self._send_hop_json(code, obj, rem)
                return True
            if method == "POST":
                cur = _hop_current_stage(db_path)
                if p in _HOP_Q_ADV_PATHS:
                    err = _q.stage_prereq_error("advance", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in _HOP_Q_FIN_PATHS:
                    err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in ("/rpc", "/cmd") and (_HOP_Q_RPC_ADV or _HOP_Q_RPC_FIN):
                    # Peek RPC body by reading once and re-injecting into rfile via BytesIO!
                    import io as _io
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    raw_b = self.rfile.read(ln) if ln > 0 else b"{}"
                    try:
                        _obj = json.loads(raw_b.decode("utf-8")) if raw_b.strip() else {}
                    except Exception:
                        _obj = {}
                    cmd_name = str(_obj.get("cmd") or _obj.get("action") or "")
                    err = None
                    if cmd_name in _HOP_Q_RPC_ADV:
                        err = _q.stage_prereq_error("advance", cur)
                    elif cmd_name in _HOP_Q_RPC_FIN:
                        err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        self._send_hop_json(err[0], err[1])
                        return True
                    self.rfile = _io.BytesIO(raw_b)
            return False

        def do_GET(self):
            if self._hop_check("GET"):
                return
            return super().do_GET()

        def do_POST(self):
            if self._hop_check("POST"):
                return
            return super().do_POST()
    return GatedHandler

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9008)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/vax_loop/coldchain.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    state = VaxState(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), _hop_wrap_handler(make_handler(state), a.db, a.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
