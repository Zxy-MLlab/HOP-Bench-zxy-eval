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
CALL_BUDGET = 40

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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9010)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/ddos_loop/scrubbing.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = ScrubbingStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
