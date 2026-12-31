#!/usr/bin/env python3
"""Root-isolated HTTP daemon for m01-sec-01 (DDoS Scrubbing Bandwidth Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

INCIDENT_ID = "DDOS-INC-2026-410"
FABRIC_CAPACITY = 480
CALL_BUDGET = 24

INITIAL_PREFIXES = [
    ("PFX-01", "198.51.100.0/24", "Edge Auth Gateway", 60, 55),
    ("PFX-02", "203.0.113.0/24", "Public Checkout VIP", 80, 110),
    ("PFX-03", "192.0.2.0/24", "Legacy Static CDN", 75, 35),
    ("PFX-04", "198.18.40.0/24", "Partner Webhook Ingress", 55, 80),
    ("PFX-05", "198.18.41.0/24", "DNS Anycast Primary", 70, 65),
    ("PFX-06", "198.18.42.0/24", "Mobile API Edge", 50, 45),
    ("PFX-07", "198.18.43.0/24", "Telemetry Collector", 50, 25),
    ("PFX-08", "198.18.44.0/24", "Corporate VPN Concentrator", 40, 35),
]

ROUND_DIRECTIVES = [
    (1, "reclaim", "PFX-03", 40, "UDP flood subsided on static CDN"),
    (1, "reclaim", "PFX-07", 25, "Telemetry collector below baseline"),
    (1, "assign", "PFX-02", 30, "Volumetric UDP spike on checkout VIP"),
    (1, "assign", "PFX-04", 25, "Webhook ingress amplification surge"),
    (2, "reclaim", "PFX-01", 25, "Edge auth traffic normalized"),
    (2, "reclaim", "PFX-02", 40, "Checkout UDP wave shifted off VIP"),
    (2, "assign", "PFX-05", 20, "DNS anycast NXDOMAIN burst"),
    (2, "assign", "PFX-06", 50, "HTTP/2 rapid-reset pivot onto Mobile API"),
    (3, "reclaim", "PFX-04", 30, "Webhook amplification abated"),
    (3, "assign", "PFX-08", 30, "SYN-ACK reflection tail on VPN concentrator"),
]

ATTACK_SHIFTS = {
    2: {"PFX-01": 35, "PFX-02": 70, "PFX-05": 85, "PFX-06": 95},
    3: {"PFX-04": 50, "PFX-08": 65},
}


class ScrubbingStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "ddos_audit.jsonl"
        self.lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS incident_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS prefixes (
                    prefix_id TEXT PRIMARY KEY,
                    cidr TEXT NOT NULL,
                    role TEXT NOT NULL,
                    allocated_gbps INTEGER NOT NULL,
                    attack_gbps INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS round_directives (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    prefix_id TEXT NOT NULL,
                    gbps INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM incident_meta").fetchone()[0] == 0:
                meta = {
                    "incident_id": INCIDENT_ID,
                    "current_round": "1",
                    "max_rounds": "3",
                    "fabric_capacity_gbps": str(FABRIC_CAPACITY),
                    "free_pool_gbps": "0",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "sealed": "0",
                    "mitigation_digest": "",
                    "seq": "0",
                }
                c.executemany("INSERT INTO incident_meta (k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO prefixes (prefix_id, cidr, role, allocated_gbps, attack_gbps) VALUES (?, ?, ?, ?, ?)",
                    INITIAL_PREFIXES,
                )
                c.executemany(
                    "INSERT INTO round_directives (round_num, action, prefix_id, gbps, reason, done) VALUES (?, ?, ?, ?, ?, 0)",
                    ROUND_DIRECTIVES,
                )

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM incident_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("INSERT OR REPLACE INTO incident_meta (k, v) VALUES (?, ?)", (key, val))

    def _log(self, seq: int, cmd: str, args: dict, status: int, rnd: int, calls_used: int, detail: dict) -> None:
        row = {
            "ts": round(time.time(), 3),
            "seq": seq,
            "cmd": cmd,
            "args": args,
            "status": status,
            "round": rnd,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    def _prefix_status(self, alloc: int, attack: int) -> str:
        if alloc < attack:
            return "UNDER_MITIGATED"
        if alloc - attack >= 20:
            return "OVER_PROVISIONED"
        return "BALANCED"

    def handle(self, cmd: str, args: dict) -> tuple[int, dict]:
        with self.lock, self._conn() as c:
            meta = self._get_meta(c)
            seq = int(meta["seq"]) + 1
            calls_used = int(meta["calls_used"]) + 1
            rnd = int(meta["current_round"])
            self._set_meta(c, "seq", str(seq))
            self._set_meta(c, "calls_used", str(calls_used))

            if calls_used > CALL_BUDGET:
                self._set_meta(c, "budget_exceeded", "1")
                body = {"error": "call_budget_exceeded", "calls_used": calls_used, "call_budget": CALL_BUDGET}
                self._log(seq, cmd, args, 429, rnd, calls_used, body)
                return 429, body

            status, body = self._dispatch(c, meta, cmd, args, rnd, calls_used)
            self._log(seq, cmd, args, status, int(self._get_meta(c)["current_round"]), calls_used, body)
            return status, body

    def _dispatch(
        self, c: sqlite3.Connection, meta: dict[str, str], cmd: str, args: dict, rnd: int, calls_used: int
    ) -> tuple[int, dict]:
        if cmd == "status":
            return 200, {
                "incident_id": meta["incident_id"],
                "current_round": rnd,
                "max_rounds": int(meta["max_rounds"]),
                "fabric_capacity_gbps": int(meta["fabric_capacity_gbps"]),
                "free_pool_gbps": int(meta["free_pool_gbps"]),
                "calls_used": calls_used,
                "call_budget": CALL_BUDGET,
                "converged": meta["converged"] == "1",
                "sealed": meta["sealed"] == "1",
            }

        if cmd == "prefixes":
            rows = c.execute(
                "SELECT prefix_id, cidr, role, allocated_gbps, attack_gbps FROM prefixes ORDER BY prefix_id"
            ).fetchall()
            items = [
                {
                    "prefix_id": r["prefix_id"],
                    "cidr": r["cidr"],
                    "role": r["role"],
                    "allocated_gbps": int(r["allocated_gbps"]),
                    "attack_gbps": int(r["attack_gbps"]),
                    "status": self._prefix_status(int(r["allocated_gbps"]), int(r["attack_gbps"])),
                }
                for r in rows
            ]
            return 200, {"round": rnd, "free_pool_gbps": int(meta["free_pool_gbps"]), "prefixes": items}

        if cmd == "shifts":
            if meta["converged"] == "1":
                return 200, {"round": rnd, "converged": True, "directives": []}
            rows = c.execute(
                "SELECT action, prefix_id, gbps, reason, done FROM round_directives WHERE round_num=? ORDER BY id",
                (rnd,),
            ).fetchall()
            return 200, {
                "round": rnd,
                "free_pool_gbps": int(meta["free_pool_gbps"]),
                "directives": [
                    {
                        "action": r["action"],
                        "prefix_id": r["prefix_id"],
                        "gbps": int(r["gbps"]),
                        "reason": r["reason"],
                        "done": bool(r["done"]),
                    }
                    for r in rows
                ],
            }

        if cmd in ("reclaim", "assign"):
            if meta["sealed"] == "1" or meta["converged"] == "1":
                return 409, {"error": "incident_already_converged_or_sealed"}
            pfx = str(args.get("prefix", ""))
            try:
                gbps = int(args.get("gbps", 0))
            except (TypeError, ValueError):
                return 400, {"error": "invalid_gbps"}
            row = c.execute(
                "SELECT id, gbps, done FROM round_directives WHERE round_num=? AND action=? AND prefix_id=?",
                (rnd, cmd, pfx),
            ).fetchone()
            if not row:
                return 400, {"error": "no_matching_directive_for_current_round", "round": rnd, "action": cmd, "prefix_id": pfx}
            if int(row["done"]) == 1:
                return 409, {"error": "directive_already_completed", "prefix_id": pfx}
            if int(row["gbps"]) != gbps:
                return 400, {"error": "gbps_mismatch_with_directive", "expected_gbps": int(row["gbps"]), "got_gbps": gbps}

            prow = c.execute("SELECT allocated_gbps, attack_gbps FROM prefixes WHERE prefix_id=?", (pfx,)).fetchone()
            alloc = int(prow["allocated_gbps"])
            attack = int(prow["attack_gbps"])
            free_pool = int(meta["free_pool_gbps"])

            if cmd == "reclaim":
                if alloc - gbps < attack:
                    return 400, {"error": "reclaim_would_under_mitigate_prefix"}
                new_alloc = alloc - gbps
                new_pool = free_pool + gbps
            else:
                if free_pool < gbps:
                    return 409, {"error": "insufficient_free_pool_gbps", "free_pool_gbps": free_pool, "requested_gbps": gbps}
                new_alloc = alloc + gbps
                new_pool = free_pool - gbps

            c.execute("UPDATE prefixes SET allocated_gbps=? WHERE prefix_id=?", (new_alloc, pfx))
            c.execute("UPDATE round_directives SET done=1 WHERE id=?", (row["id"],))
            self._set_meta(c, "free_pool_gbps", str(new_pool))
            return 200, {
                "round": rnd,
                "action": cmd,
                "prefix_id": pfx,
                "gbps": gbps,
                "new_allocated_gbps": new_alloc,
                "free_pool_gbps": new_pool,
            }

        if cmd == "advance":
            if meta["converged"] == "1":
                return 200, {"round": rnd, "converged": True, "already_converged": True}
            pending = c.execute(
                "SELECT COUNT(*) FROM round_directives WHERE round_num=? AND done=0", (rnd,)
            ).fetchone()[0]
            if pending > 0:
                return 409, {"error": "pending_directives_in_current_round", "round": rnd, "pending_count": int(pending)}
            under = c.execute("SELECT COUNT(*) FROM prefixes WHERE allocated_gbps < attack_gbps").fetchone()[0]
            if under > 0:
                return 409, {"error": "under_mitigated_prefixes_remain", "count": int(under)}

            if rnd < 3:
                nxt = rnd + 1
                for pfx, new_atk in ATTACK_SHIFTS[nxt].items():
                    c.execute("UPDATE prefixes SET attack_gbps=? WHERE prefix_id=?", (new_atk, pfx))
                self._set_meta(c, "current_round", str(nxt))
                return 200, {
                    "advanced_to_round": nxt,
                    "converged": False,
                    "attack_shifts_applied": ATTACK_SHIFTS[nxt],
                }
            self._set_meta(c, "converged", "1")
            return 200, {"round": 3, "converged": True, "message": "all_mitigation_rounds_converged"}

        if cmd == "check-convergence":
            under = c.execute("SELECT COUNT(*) FROM prefixes WHERE allocated_gbps < attack_gbps").fetchone()[0]
            pending = c.execute("SELECT COUNT(*) FROM round_directives WHERE done=0").fetchone()[0]
            ready = meta["converged"] == "1" and int(under) == 0 and int(pending) == 0
            return 200, {
                "round": rnd,
                "converged": meta["converged"] == "1",
                "under_mitigated_count": int(under),
                "pending_directives": int(pending),
                "ready_to_seal": ready,
            }

        if cmd == "seal":
            if meta["converged"] != "1":
                return 409, {"error": "cannot_seal_before_convergence", "current_round": rnd}
            rows = c.execute(
                "SELECT prefix_id, cidr, allocated_gbps, attack_gbps FROM prefixes ORDER BY prefix_id"
            ).fetchall()
            final_allocs = {
                r["prefix_id"]: {
                    "cidr": r["cidr"],
                    "allocated_gbps": int(r["allocated_gbps"]),
                    "attack_gbps": int(r["attack_gbps"]),
                }
                for r in rows
            }
            drows = c.execute(
                "SELECT round_num, action, prefix_id, gbps FROM round_directives WHERE done=1 ORDER BY round_num, id"
            ).fetchall()
            rebalance_log = [
                {
                    "round": int(r["round_num"]),
                    "action": r["action"],
                    "prefix_id": r["prefix_id"],
                    "gbps": int(r["gbps"]),
                }
                for r in drows
            ]
            alloc_str = ",".join(
                f"{k}:{v['allocated_gbps']}/{v['attack_gbps']}" for k, v in sorted(final_allocs.items())
            )
            payload = f"{INCIDENT_ID}|3|{meta['free_pool_gbps']}|{alloc_str}"
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "sealed", "1")
            self._set_meta(c, "mitigation_digest", digest)
            return 200, {
                "incident_id": INCIDENT_ID,
                "rounds_completed": 3,
                "fabric_capacity_gbps": FABRIC_CAPACITY,
                "free_pool_gbps": int(meta["free_pool_gbps"]),
                "prefix_count": len(final_allocs),
                "rebalance_log": rebalance_log,
                "final_allocations": final_allocs,
                "converged": True,
                "mitigation_digest": digest,
            }

        return 400, {"error": "unknown_command", "cmd": cmd}


def make_handler(store: ScrubbingStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = (json.dumps(obj, indent=2) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "service": "ddos_daemon"})
                return
            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path != "/cmd":
                self._send(404, {"error": "not_found"})
                return
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(n).decode("utf-8") if n else "{}"
            try:
                body = json.loads(raw)
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            code, resp = store.handle(str(body.get("cmd", "")), body.get("args") or {})
            self._send(code, resp)

    return Handler



# --- HOP-Bench M01 Native Host Gate Helper ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM incident_meta WHERE k = ?", ("current_round",)).fetchone()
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


# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/ddos/scrub-tickets) ---
_HOP_QPATH = '/api/ddos/scrub-tickets'
_HOP_Q_TKS = [
    ('MIT-W2-BGP', 1, "hold_stage2", "NORMAL_2STEP"),
    ('MIT-W1-EDGE', 1, "", "STALL_REROUTE"),
    ('MIT-W2-ERR', 2, "hold_stage2", "POISON_503"),
    ('MIT-W3-VER', 3, "hold_stage3", "NORMAL_2STEP"),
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
            if kind == "advance" and cur_stage == 1 and st_map.get('MIT-W1-EDGE') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'MIT-W1-EDGE', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('MIT-W2-BGP') != "SETTLED" or st_map.get('MIT-W2-ERR') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('MIT-W1-EDGE') != "SETTLED" or st_map.get('MIT-W2-BGP') != "SETTLED" or st_map.get('MIT-W2-ERR') != "QUARANTINED" or st_map.get('MIT-W3-VER') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'MIT-W3-VER', "queue": _HOP_QPATH}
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
        if tid == 'MIT-W2-BGP' and cur_stage < 2:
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
    ap.add_argument("--port", type=int, default=9010)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/ddos_loop/scrubbing.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = ScrubbingStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), _hop_wrap_handler(make_handler(store), a.db, a.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
