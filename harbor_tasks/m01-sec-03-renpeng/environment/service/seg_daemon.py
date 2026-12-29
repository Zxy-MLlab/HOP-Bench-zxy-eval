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
CALL_BUDGET = 40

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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9012)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/seg_loop/segmentation.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = SegmentationStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
