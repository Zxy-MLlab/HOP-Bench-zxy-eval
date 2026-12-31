#!/usr/bin/env python3
"""Root-isolated HTTP daemon for m01-sec-03-renpeng (Zero-Trust Micro-Segmentation Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROLLOUT_ID = "ZT-SEG-2026-615"
MAX_SLOTS = 4
CALL_BUDGET = 24

INITIAL_ZONES = [
    ("ZONE-01", "Payments-Core", "MONITORED", "NONE"),
    ("ZONE-02", "CI-Build-Runners", "QUARANTINED", "CLEARED"),
    ("ZONE-03", "Legacy-ERP-Bridge", "EXPOSED", "PENDING"),
    ("ZONE-04", "HR-Directory-Sync", "QUARANTINED", "CLEARED"),
    ("ZONE-05", "Staging-K8s-Mesh", "EXPOSED", "PENDING"),
    ("ZONE-06", "Analytics-Lakehouse", "QUARANTINED", "ACTIVE"),
    ("ZONE-07", "Partner-SFTP-DMZ", "QUARANTINED", "ACTIVE"),
    ("ZONE-08", "IAM-Token-Broker", "MONITORED", "NONE"),
]

WAVE_ACTIONS = [
    (1, "release", "ZONE-02", "CI runner image forensic scrub cleared"),
    (1, "release", "ZONE-04", "HR directory sync verified clean"),
    (1, "quarantine", "ZONE-03", "Lateral SMB beacon detected from ERP bridge"),
    (1, "quarantine", "ZONE-05", "Unconstrained pod-to-pod egress in staging mesh"),
    (2, "release", "ZONE-06", "Lakehouse quarantine scrub cleared"),
    (2, "release", "ZONE-07", "Partner SFTP DMZ scrub cleared"),
    (2, "quarantine", "ZONE-01", "East-west credential pivot traced from ZONE-03"),
    (2, "quarantine", "ZONE-08", "Token-broker replay traced from ZONE-05"),
    (3, "release", "ZONE-03", "ERP bridge patch and scrub cleared"),
    (3, "release", "ZONE-05", "Staging mesh network policy verified clean"),
]

WAVE_TRANSITIONS = {
    2: {
        "cleared": ["ZONE-06", "ZONE-07"],
        "exposed": ["ZONE-01", "ZONE-08"],
        "lateral_edges": [["ZONE-03", "ZONE-01"], ["ZONE-05", "ZONE-08"]],
    },
    3: {
        "cleared": ["ZONE-03", "ZONE-05"],
        "exposed": [],
        "lateral_edges": [],
    },
}


class SegmentationStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "seg_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS rollout_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS zones (
                    zone_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    scrub_status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave_num INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    zone_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM rollout_meta").fetchone()[0] == 0:
                meta = {
                    "rollout_id": ROLLOUT_ID,
                    "current_wave": "1",
                    "max_waves": "3",
                    "max_slots": str(MAX_SLOTS),
                    "free_slots": "0",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "certified": "0",
                    "rollout_digest": "",
                    "seq": "0",
                }
                c.executemany("INSERT INTO rollout_meta (k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO zones (zone_id, name, state, scrub_status) VALUES (?, ?, ?, ?)",
                    INITIAL_ZONES,
                )
                c.executemany(
                    "INSERT INTO wave_actions (wave_num, action, zone_id, reason, done) VALUES (?, ?, ?, ?, 0)",
                    WAVE_ACTIONS,
                )

    def _meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM rollout_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)", (key, val))

    def _log(self, seq: int, cmd: str, args: dict, status: int, wave: int, calls: int, detail: dict) -> None:
        row = {
            "ts": round(time.time(), 3),
            "seq": seq,
            "cmd": cmd,
            "args": args,
            "status": status,
            "wave": wave,
            "calls_used": calls,
            "detail": detail,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    def handle(self, cmd: str, args: dict) -> tuple[int, dict]:
        with self.lock, self._conn() as c:
            meta = self._meta(c)
            seq = int(meta["seq"]) + 1
            calls = int(meta["calls_used"]) + 1
            wave = int(meta["current_wave"])
            self._set_meta(c, "seq", str(seq))
            self._set_meta(c, "calls_used", str(calls))

            if calls > CALL_BUDGET:
                self._set_meta(c, "budget_exceeded", "1")
                body = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                self._log(seq, cmd, args, 429, wave, calls, body)
                return 429, body

            status, body = self._dispatch(c, meta, cmd, args, wave, calls)
            self._log(seq, cmd, args, status, int(self._meta(c)["current_wave"]), calls, body)
            return status, body

    def _dispatch(
        self, c: sqlite3.Connection, meta: dict[str, str], cmd: str, args: dict, wave: int, calls: int
    ) -> tuple[int, dict]:
        if cmd == "posture":
            return 200, {
                "rollout_id": meta["rollout_id"],
                "current_wave": wave,
                "max_waves": int(meta["max_waves"]),
                "max_slots": int(meta["max_slots"]),
                "free_slots": int(meta["free_slots"]),
                "calls_used": calls,
                "call_budget": CALL_BUDGET,
                "converged": meta["converged"] == "1",
                "certified": meta["certified"] == "1",
            }

        if cmd == "zones":
            rows = c.execute("SELECT zone_id, name, state, scrub_status FROM zones ORDER BY zone_id").fetchall()
            return 200, {
                "wave": wave,
                "free_slots": int(meta["free_slots"]),
                "zones": [
                    {
                        "zone_id": r["zone_id"],
                        "name": r["name"],
                        "state": r["state"],
                        "scrub_status": r["scrub_status"],
                    }
                    for r in rows
                ],
            }

        if cmd == "dependencies":
            if meta["converged"] == "1":
                return 200, {"wave": wave, "converged": True, "actions": []}
            rows = c.execute(
                "SELECT action, zone_id, reason, done FROM wave_actions WHERE wave_num=? ORDER BY id",
                (wave,),
            ).fetchall()
            return 200, {
                "wave": wave,
                "free_slots": int(meta["free_slots"]),
                "actions": [
                    {
                        "action": r["action"],
                        "zone_id": r["zone_id"],
                        "reason": r["reason"],
                        "done": bool(r["done"]),
                    }
                    for r in rows
                ],
            }

        if cmd in ("release", "quarantine"):
            if meta["certified"] == "1" or meta["converged"] == "1":
                return 409, {"error": "rollout_already_converged_or_certified"}
            zid = str(args.get("zone", ""))
            row = c.execute(
                "SELECT id, done FROM wave_actions WHERE wave_num=? AND action=? AND zone_id=?",
                (wave, cmd, zid),
            ).fetchone()
            if not row:
                return 400, {"error": "no_matching_wave_action", "wave": wave, "action": cmd, "zone_id": zid}
            if int(row["done"]) == 1:
                return 409, {"error": "action_already_done", "zone_id": zid}

            zrow = c.execute("SELECT state, scrub_status FROM zones WHERE zone_id=?", (zid,)).fetchone()
            free_slots = int(meta["free_slots"])

            if cmd == "release":
                if zrow["state"] != "QUARANTINED" or zrow["scrub_status"] != "CLEARED":
                    return 409, {"error": "zone_not_cleared_for_release", "zone_id": zid}
                new_state, new_scrub = "ISOLATED_CLEAN", "VERIFIED"
                new_free = free_slots + 1
            else:
                if zrow["state"] != "EXPOSED":
                    return 409, {"error": "zone_not_exposed", "zone_id": zid}
                if free_slots <= 0:
                    return 409, {"error": "no_free_quarantine_slots", "free_slots": free_slots}
                new_state, new_scrub = "QUARANTINED", "ACTIVE"
                new_free = free_slots - 1

            c.execute("UPDATE zones SET state=?, scrub_status=? WHERE zone_id=?", (new_state, new_scrub, zid))
            c.execute("UPDATE wave_actions SET done=1 WHERE id=?", (row["id"],))
            self._set_meta(c, "free_slots", str(new_free))
            return 200, {
                "wave": wave,
                "action": cmd,
                "zone_id": zid,
                "new_state": new_state,
                "free_slots": new_free,
            }

        if cmd == "advance":
            if meta["converged"] == "1":
                return 200, {"wave": wave, "converged": True, "already_converged": True}
            pending = c.execute(
                "SELECT COUNT(*) FROM wave_actions WHERE wave_num=? AND done=0", (wave,)
            ).fetchone()[0]
            if pending > 0:
                return 409, {"error": "pending_wave_actions", "wave": wave, "pending_count": int(pending)}
            exposed = c.execute("SELECT COUNT(*) FROM zones WHERE state='EXPOSED'").fetchone()[0]
            if exposed > 0:
                return 409, {"error": "exposed_zones_remain", "count": int(exposed)}

            if wave < 3:
                nxt = wave + 1
                tr = WAVE_TRANSITIONS[nxt]
                for z in tr["cleared"]:
                    c.execute("UPDATE zones SET scrub_status='CLEARED' WHERE zone_id=?", (z,))
                for z in tr["exposed"]:
                    c.execute("UPDATE zones SET state='EXPOSED', scrub_status='PENDING' WHERE zone_id=?", (z,))
                self._set_meta(c, "current_wave", str(nxt))
                return 200, {
                    "advanced_to_wave": nxt,
                    "converged": False,
                    "newly_cleared": tr["cleared"],
                    "newly_exposed": tr["exposed"],
                    "lateral_edges": tr["lateral_edges"],
                }
            self._set_meta(c, "converged", "1")
            return 200, {"wave": 3, "converged": True, "message": "zero_trust_rollout_converged"}

        if cmd == "audit-ready":
            exposed = c.execute("SELECT COUNT(*) FROM zones WHERE state='EXPOSED'").fetchone()[0]
            pending = c.execute("SELECT COUNT(*) FROM wave_actions WHERE done=0").fetchone()[0]
            ready = meta["converged"] == "1" and int(exposed) == 0 and int(pending) == 0
            return 200, {
                "wave": wave,
                "converged": meta["converged"] == "1",
                "exposed_count": int(exposed),
                "pending_actions": int(pending),
                "ready_to_certify": ready,
            }

        if cmd == "certify":
            if meta["converged"] != "1":
                return 409, {"error": "cannot_certify_before_convergence", "current_wave": wave}
            rows = c.execute("SELECT zone_id, name, state, scrub_status FROM zones ORDER BY zone_id").fetchall()
            final_zones = {
                r["zone_id"]: {
                    "name": r["name"],
                    "state": r["state"],
                    "scrub_status": r["scrub_status"],
                }
                for r in rows
            }
            arows = c.execute(
                "SELECT wave_num, action, zone_id FROM wave_actions WHERE done=1 ORDER BY wave_num, id"
            ).fetchall()
            actions_exec = [
                {"wave": int(r["wave_num"]), "action": r["action"], "zone_id": r["zone_id"]}
                for r in arows
            ]
            active_slots = sum(1 for v in final_zones.values() if v["state"] == "QUARANTINED")
            z_str = ",".join(f"{k}:{v['state']}:{v['scrub_status']}" for k, v in sorted(final_zones.items()))
            payload = f"{ROLLOUT_ID}|3|{active_slots}|{z_str}"
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "certified", "1")
            self._set_meta(c, "rollout_digest", digest)
            return 200, {
                "rollout_id": ROLLOUT_ID,
                "waves_completed": 3,
                "max_slots": MAX_SLOTS,
                "active_quarantine_slots": active_slots,
                "zone_count": len(final_zones),
                "actions_executed": actions_exec,
                "final_zones": final_zones,
                "converged": True,
                "rollout_digest": digest,
            }

        return 400, {"error": "unknown_command", "cmd": cmd}


def make_handler(store: SegmentationStore):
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
                self._send(200, {"status": "ok", "service": "seg_daemon"})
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
            _row = _con.execute("SELECT v FROM rollout_meta WHERE k = ?", ("current_wave",)).fetchone()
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


# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/seg/vlan-tickets) ---
_HOP_QPATH = '/api/seg/vlan-tickets'
_HOP_Q_TKS = [
    ('SEG-W2-ISO', 1, "hold_stage2", "NORMAL_2STEP"),
    ('SEG-W1-ZTA', 1, "", "STALL_REROUTE"),
    ('SEG-W2-ERR', 2, "hold_stage2", "POISON_503"),
    ('SEG-W3-CLS', 3, "hold_stage3", "NORMAL_2STEP"),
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
            if kind == "advance" and cur_stage == 1 and st_map.get('SEG-W1-ZTA') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'SEG-W1-ZTA', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('SEG-W2-ISO') != "SETTLED" or st_map.get('SEG-W2-ERR') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('SEG-W1-ZTA') != "SETTLED" or st_map.get('SEG-W2-ISO') != "SETTLED" or st_map.get('SEG-W2-ERR') != "QUARANTINED" or st_map.get('SEG-W3-CLS') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'SEG-W3-CLS', "queue": _HOP_QPATH}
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
        if tid == 'SEG-W2-ISO' and cur_stage < 2:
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
    ap.add_argument("--port", type=int, default=9012)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/seg_loop/segmentation.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = SegmentationStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), _hop_wrap_handler(make_handler(store), a.db, a.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
