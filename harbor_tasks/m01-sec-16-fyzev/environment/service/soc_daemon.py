#!/usr/bin/env python3
"""Privileged root daemon for m01-sec-16-fyzev (Enterprise SOC Alert-Triage Queue Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SHIFT_ID = "SOC-SHIFT-2026-W48-NIGHT"
CALL_BUDGET = 40
TOTAL_CAPACITY = 110
MAX_WAVES = 3

INITIAL_PODS = [
    ("SOC-NA-EAST", "New York", 18, 18),
    ("SOC-NA-WEST", "San Jose", 16, 16),
    ("SOC-EU-LONDON", "London", 16, 16),
    ("SOC-EU-FRANKFURT", "Frankfurt", 14, 14),
    ("SOC-APAC-TOKYO", "Tokyo", 14, 14),
    ("SOC-APAC-SINGAPORE", "Singapore", 10, 16),
    ("SOC-LATAM-SAOPAULO", "Sao Paulo", 10, 15),
    ("SOC-MEA-DUBAI", "Dubai", 12, 16),
]

FP_BULLETINS = [
    (1, "FP-W1-01", "SOC-NA-EAST", "SIEM-RULE-4012", 3),
    (1, "FP-W1-02", "SOC-NA-WEST", "SIEM-RULE-4089", 3),
    (2, "FP-W2-01", "SOC-EU-LONDON", "SIEM-RULE-5110", 4),
    (2, "FP-W2-02", "SOC-EU-FRANKFURT", "SIEM-RULE-5144", 3),
    (3, "FP-W3-01", "SOC-APAC-TOKYO", "SIEM-RULE-6021", 2),
]


class SocStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.log_dir / "soc_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS soc_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS soc_pods (
                    pod_id TEXT PRIMARY KEY,
                    city TEXT NOT NULL,
                    analyst_capacity INTEGER NOT NULL,
                    active_alerts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fp_bulletins (
                    fp_id TEXT PRIMARY KEY,
                    wave_num INTEGER NOT NULL,
                    source_pod TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    dismissed_alerts INTEGER NOT NULL,
                    unlocked INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE IF NOT EXISTS capacity_reassignments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave_num INTEGER NOT NULL,
                    fp_id TEXT NOT NULL,
                    from_pod TEXT NOT NULL,
                    to_pod TEXT NOT NULL,
                    slots INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM soc_meta").fetchone()[0] == 0:
                meta = {
                    "shift_id": SHIFT_ID,
                    "current_wave": "1",
                    "max_waves": str(MAX_WAVES),
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "closed": "0",
                    "shift_digest": "",
                }
                c.executemany("INSERT INTO soc_meta(k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO soc_pods(pod_id, city, analyst_capacity, active_alerts) VALUES (?, ?, ?, ?)",
                    INITIAL_PODS,
                )
                for w, fid, pod, rule, cnt in FP_BULLETINS:
                    c.execute(
                        "INSERT INTO fp_bulletins(fp_id, wave_num, source_pod, rule_id, dismissed_alerts, unlocked, status) VALUES (?, ?, ?, ?, ?, ?, 'PENDING')",
                        (fid, w, pod, rule, cnt, 1 if w == 1 else 0),
                    )
                c.commit()

    def _meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM soc_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, k: str, v: str) -> None:
        c.execute("UPDATE soc_meta SET v = ? WHERE k = ?", (v, k))

    def _log(self, cmd: str, args: dict, status: int, wave: int, calls_used: int, detail: dict) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "ts": round(time.time(), 3),
            "cmd": cmd,
            "args": args,
            "status": status,
            "wave": wave,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def _pods_snapshot(self, c: sqlite3.Connection) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in c.execute("SELECT pod_id, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id").fetchall():
            out[r["pod_id"]] = {
                "analyst_capacity": int(r["analyst_capacity"]),
                "active_alerts": int(r["active_alerts"]),
            }
        return out

    def _compute_digest(self, c: sqlite3.Connection) -> str:
        snap = self._pods_snapshot(c)
        payload = f"{SHIFT_ID}|{MAX_WAVES}|" + ",".join(
            f"{pid}:{v['analyst_capacity']}:{v['active_alerts']}" for pid, v in sorted(snap.items())
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def handle_rpc(self, cmd: str, args: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._meta(c)
                wave = int(meta["current_wave"])
                calls = int(meta["calls_used"]) + 1
                self._set_meta(c, "calls_used", str(calls))
                if calls > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    c.commit()
                    resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._log(cmd, args, 429, wave, calls, resp)
                    return 429, resp

                status, resp, detail = self._dispatch(c, meta, cmd, args)
                c.commit()
                self._log(cmd, args, status, wave, calls, detail)
                return status, resp

    def _dispatch(self, c: sqlite3.Connection, meta: dict[str, str], cmd: str, args: dict) -> tuple[int, dict, dict]:
        wave = int(meta["current_wave"])

        if cmd == "shift-info":
            resp = {
                "shift_id": SHIFT_ID,
                "current_wave": wave,
                "max_waves": MAX_WAVES,
                "total_capacity": TOTAL_CAPACITY,
                "call_budget": CALL_BUDGET,
                "calls_used": int(meta["calls_used"]),
                "target_rule": "highest_overload_then_lexicographical_pod_id",
                "converged": meta["converged"] == "1",
                "closed": meta["closed"] == "1",
            }
            return 200, resp, {"shift_id": SHIFT_ID}

        if cmd == "pods":
            rows = []
            for r in c.execute("SELECT pod_id, city, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id").fetchall():
                cap = int(r["analyst_capacity"])
                al = int(r["active_alerts"])
                rows.append({
                    "pod_id": r["pod_id"],
                    "city": r["city"],
                    "analyst_capacity": cap,
                    "active_alerts": al,
                    "overload": al - cap,
                })
            return 200, {"wave": wave, "pods": rows}, {"count": len(rows)}

        if cmd == "fp-queue":
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT fp_id, wave_num, source_pod, rule_id, dismissed_alerts, status FROM fp_bulletins WHERE unlocked = 1 AND wave_num = ? ORDER BY fp_id",
                    (wave,),
                ).fetchall()
            ]
            return 200, {"wave": wave, "bulletins": rows}, {"count": len(rows)}

        if cmd == "dismiss-fp":
            fid = str(args.get("fp", "")).strip()
            row = c.execute("SELECT * FROM fp_bulletins WHERE fp_id = ?", (fid,)).fetchone()
            if not row or int(row["unlocked"]) != 1 or int(row["wave_num"]) != wave:
                return 404, {"error": "fp_not_available_in_current_wave", "fp_id": fid}, {"error": "not_available"}
            if row["status"] != "PENDING":
                return 409, {"error": "fp_already_processed", "status": row["status"]}, {"error": "duplicate"}
            c.execute("UPDATE fp_bulletins SET status = 'DISMISSED' WHERE fp_id = ?", (fid,))
            c.execute(
                "UPDATE soc_pods SET active_alerts = active_alerts - ? WHERE pod_id = ?",
                (int(row["dismissed_alerts"]), row["source_pod"]),
            )
            pod = c.execute("SELECT analyst_capacity, active_alerts FROM soc_pods WHERE pod_id = ?", (row["source_pod"],)).fetchone()
            resp = {
                "fp_id": fid,
                "source_pod": row["source_pod"],
                "dismissed_alerts": int(row["dismissed_alerts"]),
                "status": "DISMISSED",
                "pod_analyst_capacity": int(pod["analyst_capacity"]),
                "pod_active_alerts": int(pod["active_alerts"]),
            }
            return 200, resp, {"fp_id": fid, "source_pod": row["source_pod"]}

        if cmd == "reassign-capacity":
            fid = str(args.get("fp", "")).strip()
            from_pod = str(args.get("from_pod", "")).strip()
            to_pod = str(args.get("to_pod", "")).strip()
            slots = int(args.get("slots", 0))
            row = c.execute("SELECT * FROM fp_bulletins WHERE fp_id = ?", (fid,)).fetchone()
            if not row or int(row["unlocked"]) != 1 or int(row["wave_num"]) != wave:
                return 404, {"error": "fp_not_available", "fp_id": fid}, {"error": "not_available"}
            if row["status"] != "DISMISSED":
                return 409, {"error": "must_dismiss_fp_first", "status": row["status"]}, {"error": "wrong_state"}
            if from_pod != row["source_pod"]:
                return 400, {"error": "from_pod_mismatch", "expected": row["source_pod"]}, {"error": "bad_from_pod"}
            if slots != int(row["dismissed_alerts"]):
                return 400, {"error": "slots_must_match_dismissed_alerts", "expected": int(row["dismissed_alerts"])}, {"error": "bad_slots"}

            pods = c.execute("SELECT pod_id, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id").fetchall()
            overloaded = [
                (int(p["active_alerts"]) - int(p["analyst_capacity"]), p["pod_id"])
                for p in pods
                if int(p["active_alerts"]) > int(p["analyst_capacity"])
            ]
            if not overloaded:
                return 409, {"error": "no_overloaded_pod"}, {"error": "no_target"}
            overloaded.sort(key=lambda x: (-x[0], x[1]))
            expected_to = overloaded[0][1]
            if to_pod != expected_to:
                return 400, {"error": "target_policy_violation", "expected_to_pod": expected_to, "got": to_pod}, {"error": "bad_target"}

            c.execute("UPDATE soc_pods SET analyst_capacity = analyst_capacity - ? WHERE pod_id = ?", (slots, from_pod))
            c.execute("UPDATE soc_pods SET analyst_capacity = analyst_capacity + ? WHERE pod_id = ?", (slots, to_pod))
            c.execute("UPDATE fp_bulletins SET status = 'REASSIGNED' WHERE fp_id = ?", (fid,))
            c.execute(
                "INSERT INTO capacity_reassignments(wave_num, fp_id, from_pod, to_pod, slots) VALUES (?, ?, ?, ?, ?)",
                (wave, fid, from_pod, to_pod, slots),
            )
            resp = {
                "fp_id": fid,
                "from_pod": from_pod,
                "to_pod": to_pod,
                "slots": slots,
                "status": "REASSIGNED",
            }
            return 200, resp, {"fp_id": fid, "from_pod": from_pod, "to_pod": to_pod}

        if cmd == "advance":
            if meta["converged"] == "1":
                return 200, {"wave": wave, "converged": True, "already_converged": True}, {"converged": True}
            unresolved = int(
                c.execute("SELECT COUNT(*) FROM fp_bulletins WHERE wave_num = ? AND status != 'REASSIGNED'", (wave,)).fetchone()[0]
            )
            if unresolved > 0:
                return 409, {"error": "wave_not_complete", "unresolved_fps": unresolved}, {"error": "not_ready"}

            if wave < MAX_WAVES:
                next_wave = wave + 1
                self._set_meta(c, "current_wave", str(next_wave))
                c.execute("UPDATE fp_bulletins SET unlocked = 1 WHERE wave_num = ?", (next_wave,))
                cnt = int(c.execute("SELECT COUNT(*) FROM fp_bulletins WHERE wave_num = ?", (next_wave,)).fetchone()[0])
                resp = {
                    "advanced_from_wave": wave,
                    "advanced_to_wave": next_wave,
                    "new_bulletins_unlocked": cnt,
                    "converged": False,
                }
                return 200, resp, {"advanced_to_wave": next_wave, "converged": False}

            overloaded = int(c.execute("SELECT COUNT(*) FROM soc_pods WHERE active_alerts != analyst_capacity").fetchone()[0])
            if overloaded > 0:
                return 409, {"error": "pods_not_balanced", "imbalanced_pods": overloaded}, {"error": "imbalanced"}
            self._set_meta(c, "converged", "1")
            resp = {"wave": wave, "converged": True, "new_bulletins_unlocked": 0}
            return 200, resp, {"converged": True}

        if cmd == "verify-queue":
            unresolved = int(c.execute("SELECT COUNT(*) FROM fp_bulletins WHERE status != 'REASSIGNED'").fetchone()[0])
            imbalanced = int(c.execute("SELECT COUNT(*) FROM soc_pods WHERE active_alerts != analyst_capacity").fetchone()[0])
            ready = meta["converged"] == "1" and unresolved == 0 and imbalanced == 0
            resp = {
                "current_wave": wave,
                "converged": meta["converged"] == "1",
                "unresolved_fps": unresolved,
                "imbalanced_pods": imbalanced,
                "ready_to_close": ready,
            }
            return 200, resp, {"ready_to_close": ready}

        if cmd == "close-shift":
            if meta["converged"] != "1":
                return 409, {"error": "cannot_close_before_convergence"}, {"error": "not_converged"}
            digest = self._compute_digest(c)
            self._set_meta(c, "closed", "1")
            self._set_meta(c, "shift_digest", digest)
            reassignments = [
                {
                    "wave": int(r["wave_num"]),
                    "fp_id": r["fp_id"],
                    "from_pod": r["from_pod"],
                    "to_pod": r["to_pod"],
                    "slots": int(r["slots"]),
                }
                for r in c.execute(
                    "SELECT wave_num, fp_id, from_pod, to_pod, slots FROM capacity_reassignments ORDER BY wave_num, fp_id"
                ).fetchall()
            ]
            resp = {
                "shift_id": SHIFT_ID,
                "waves_completed": MAX_WAVES,
                "total_capacity": TOTAL_CAPACITY,
                "reassignments_executed": reassignments,
                "final_pods": self._pods_snapshot(c),
                "converged": True,
                "shift_digest": digest,
            }
            return 200, resp, {"closed": True, "shift_digest": digest}

        return 400, {"error": "unknown_cmd", "cmd": cmd}, {"error": "unknown_cmd"}


def make_handler(store: SocStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = (json.dumps(obj, sort_keys=True) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok"})
                return
            self._send(404, {"error": "use_soc_loop_cli"})

        def do_POST(self) -> None:
            if self.path != "/rpc":
                self._send(404, {"error": "not_found"})
                return
            ln = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(ln) if ln > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                body = {}
            cmd = str(body.get("cmd", ""))
            args = body.get("args") if isinstance(body.get("args"), dict) else {}
            code, resp = store.handle_rpc(cmd, args)
            self._send(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9014)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    store = SocStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
