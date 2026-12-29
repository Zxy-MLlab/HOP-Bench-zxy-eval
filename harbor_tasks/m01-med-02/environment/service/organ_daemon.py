#!/usr/bin/env python3
"""Root-isolated daemon for m01-med-02 (Regional Organ-Allocation Waitlist Multi-Round Matching Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MATCH_RUN_ID = "MATCH-REG4-2026-02"
CALL_BUDGET = 40

TRANSPLANT_CENTERS = [
    ("CTR-01", "St. Jude Metro Transplant", "Region-4A", "O/A"),
    ("CTR-02", "Cascade University Medical", "Region-4A", "O/B"),
    ("CTR-03", "Harborview Organ Institute", "Region-4B", "A/AB"),
    ("CTR-04", "Piedmont Surgical Center", "Region-4B", "O/A"),
    ("CTR-05", "Great Lakes Clinical", "Region-4C", "B/AB"),
    ("CTR-06", "Redwood Memorial Hospital", "Region-4C", "O/A"),
    ("CTR-07", "Chesapeake Transplant Unit", "Region-4D", "A/B"),
    ("CTR-08", "Summit Regional Medical", "Region-4D", "O/AB"),
]

INITIAL_ORGANS = [
    ("ORG-K1", "Left Kidney", "O", "CTR-01", "CAND-101", "OFFERED"),
    ("ORG-K2", "Right Kidney", "A", "CTR-03", "CAND-301", "ACCEPTED"),
    ("ORG-L1", "Liver", "O", "CTR-02", "CAND-201", "OFFERED"),
    ("ORG-H1", "Heart", "B", "CTR-05", "CAND-501", "ACCEPTED"),
    ("ORG-P1", "Pancreas", "A", "CTR-07", "CAND-701", "ACCEPTED"),
    ("ORG-U1", "Lung", "AB", "CTR-08", "CAND-801", "ACCEPTED"),
]

GATED_OFFER_ROUNDS = {
    1: [
        ("ORG-K1", "CTR-01", "CAND-101", "POSITIVE_T_CELL_CROSSMATCH", "CTR-04", "CAND-402"),
        ("ORG-L1", "CTR-02", "CAND-201", "DSA_INCOMPATIBILITY", "CTR-06", "CAND-602"),
    ],
    2: [
        ("ORG-L1", "CTR-06", "CAND-602", "LATE_VIRTUAL_CROSSMATCH_POSITIVE", "CTR-08", "CAND-803"),
        ("ORG-H1", "CTR-05", "CAND-501", "RECIPIENT_ICU_DECOMPENSATION", "CTR-07", "CAND-702"),
    ],
    3: [
        ("ORG-U1", "CTR-08", "CAND-801", "FINAL_B_CELL_CROSSMATCH_DECLINE", "CTR-03", "CAND-303"),
    ],
}


class OrganMatchStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.log_dir / "organ_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS match_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS centers (
                    center_id TEXT PRIMARY KEY,
                    center_name TEXT NOT NULL,
                    subregion TEXT NOT NULL,
                    blood_groups TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS organs (
                    organ_id TEXT PRIMARY KEY,
                    organ_type TEXT NOT NULL,
                    blood_type TEXT NOT NULL,
                    assigned_center TEXT NOT NULL,
                    assigned_candidate TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS round_declines (
                    round_num INTEGER NOT NULL,
                    organ_id TEXT NOT NULL,
                    declining_center TEXT NOT NULL,
                    declining_candidate TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    next_center TEXT NOT NULL,
                    next_candidate TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (round_num, organ_id)
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM match_meta").fetchone()[0] == 0:
                meta = {
                    "match_run_id": MATCH_RUN_ID,
                    "current_round": "1",
                    "converged": "0",
                    "locked": "0",
                    "allocation_digest": "",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                }
                c.executemany("INSERT INTO match_meta (k, v) VALUES (?, ?)", meta.items())
                c.executemany(
                    "INSERT INTO centers (center_id, center_name, subregion, blood_groups) VALUES (?, ?, ?, ?)",
                    TRANSPLANT_CENTERS,
                )
                c.executemany(
                    "INSERT INTO organs (organ_id, organ_type, blood_type, assigned_center, assigned_candidate, status) VALUES (?, ?, ?, ?, ?, ?)",
                    INITIAL_ORGANS,
                )
                for oid, dc, dca, reason, nc, nca in GATED_OFFER_ROUNDS[1]:
                    c.execute(
                        "INSERT INTO round_declines (round_num, organ_id, declining_center, declining_candidate, reason, next_center, next_candidate, status) VALUES (1, ?, ?, ?, ?, ?, ?, 'PENDING_DECLINE')",
                        (oid, dc, dca, reason, nc, nca),
                    )
                c.commit()

    def _meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM match_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, k: str, v: str) -> None:
        c.execute("INSERT OR REPLACE INTO match_meta (k, v) VALUES (?, ?)", (k, v))

    def _log(self, cmd: str, args: dict, status: int, rnd: int, converged: bool, calls_used: int, detail: dict) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "cmd": cmd,
            "args": args,
            "status": status,
            "round": rnd,
            "converged": converged,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def handle_cmd(self, cmd: str, args: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._meta(c)
                calls_used = int(meta["calls_used"]) + 1
                self._set_meta(c, "calls_used", str(calls_used))
                rnd = int(meta["current_round"])
                converged = meta["converged"] == "1"

                if calls_used > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    c.commit()
                    body = {"error": "call_budget_exceeded", "calls_used": calls_used, "call_budget": CALL_BUDGET}
                    self._log(cmd, args, 429, rnd, converged, calls_used, body)
                    return 429, body

                unresolved = int(
                    c.execute(
                        "SELECT COUNT(*) FROM round_declines WHERE round_num=? AND status != 'CASCADED'",
                        (rnd,),
                    ).fetchone()[0]
                )

                if cmd == "match-info":
                    org_rows = c.execute("SELECT * FROM organs ORDER BY organ_id").fetchall()
                    status, body = 200, {
                        "match_run_id": MATCH_RUN_ID,
                        "current_round": rnd,
                        "unresolved_declines": unresolved,
                        "converged": converged,
                        "locked": meta["locked"] == "1",
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                        "organs": [dict(r) for r in org_rows],
                    }
                elif cmd == "centers":
                    c_rows = c.execute("SELECT * FROM centers ORDER BY center_id").fetchall()
                    status, body = 200, {
                        "current_round": rnd,
                        "centers": [dict(r) for r in c_rows],
                    }
                elif cmd == "declines":
                    d_rows = c.execute(
                        "SELECT round_num, organ_id, declining_center, declining_candidate, reason, next_center, next_candidate, status FROM round_declines WHERE round_num=? ORDER BY organ_id",
                        (rnd,),
                    ).fetchall()
                    status, body = 200, {
                        "round": rnd,
                        "converged": converged,
                        "declines": [dict(r) for r in d_rows],
                    }
                elif cmd == "record-decline":
                    oid = str(args.get("organ", "")).strip()
                    row = c.execute(
                        "SELECT * FROM round_declines WHERE round_num=? AND organ_id=?",
                        (rnd, oid),
                    ).fetchone()
                    if not row:
                        status, body = 400, {"error": "no_decline_for_organ_in_round", "round": rnd, "organ_id": oid}
                    elif row["status"] != "PENDING_DECLINE":
                        status, body = 409, {"error": "decline_already_recorded", "round": rnd, "organ_id": oid, "status": row["status"]}
                    else:
                        c.execute(
                            "UPDATE round_declines SET status='DECLINED' WHERE round_num=? AND organ_id=?",
                            (rnd, oid),
                        )
                        c.execute("UPDATE organs SET status='DECLINED' WHERE organ_id=?", (oid,))
                        status, body = 200, {
                            "round": rnd,
                            "organ_id": oid,
                            "declining_center": row["declining_center"],
                            "reason": row["reason"],
                            "next_center": row["next_center"],
                            "next_candidate": row["next_candidate"],
                        }
                elif cmd == "cascade":
                    oid = str(args.get("organ", "")).strip()
                    ctr = str(args.get("center", "")).strip()
                    cand = str(args.get("candidate", "")).strip()
                    row = c.execute(
                        "SELECT * FROM round_declines WHERE round_num=? AND organ_id=?",
                        (rnd, oid),
                    ).fetchone()
                    if not row:
                        status, body = 400, {"error": "no_decline_record_for_organ", "round": rnd, "organ_id": oid}
                    elif row["status"] == "PENDING_DECLINE":
                        status, body = 400, {"error": "must_record_decline_before_cascade", "organ_id": oid}
                    elif row["status"] == "CASCADED":
                        status, body = 409, {"error": "already_cascaded", "organ_id": oid}
                    elif ctr != row["next_center"] or cand != row["next_candidate"]:
                        status, body = 400, {
                            "error": "invalid_priority_cascade_target",
                            "expected_center": row["next_center"],
                            "expected_candidate": row["next_candidate"],
                        }
                    else:
                        c.execute(
                            "UPDATE organs SET assigned_center=?, assigned_candidate=?, status='ACCEPTED' WHERE organ_id=?",
                            (ctr, cand, oid),
                        )
                        c.execute(
                            "UPDATE round_declines SET status='CASCADED' WHERE round_num=? AND organ_id=?",
                            (rnd, oid),
                        )
                        rem = int(
                            c.execute(
                                "SELECT COUNT(*) FROM round_declines WHERE round_num=? AND status != 'CASCADED'",
                                (rnd,),
                            ).fetchone()[0]
                        )
                        status, body = 200, {
                            "round": rnd,
                            "organ_id": oid,
                            "assigned_center": ctr,
                            "assigned_candidate": cand,
                            "status": "ACCEPTED",
                            "unresolved_declines": rem,
                        }
                elif cmd == "advance":
                    if converged:
                        status, body = 409, {"error": "already_converged", "round": rnd, "converged": True}
                    elif unresolved > 0:
                        status, body = 400, {"error": "unresolved_declines_remaining", "unresolved_declines": unresolved}
                    elif rnd < 3:
                        nxt = rnd + 1
                        self._set_meta(c, "current_round", str(nxt))
                        for oid, dc, dca, reason, nc, nca in GATED_OFFER_ROUNDS[nxt]:
                            c.execute(
                                "INSERT INTO round_declines (round_num, organ_id, declining_center, declining_candidate, reason, next_center, next_candidate, status) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING_DECLINE')",
                                (nxt, oid, dc, dca, reason, nc, nca),
                            )
                            c.execute("UPDATE organs SET status='OFFERED' WHERE organ_id=?", (oid,))
                        rnd = nxt
                        status, body = 200, {
                            "advanced_to_round": nxt,
                            "converged": False,
                            "new_crossmatch_declines": len(GATED_OFFER_ROUNDS[nxt]),
                        }
                    else:
                        self._set_meta(c, "converged", "1")
                        converged = True
                        status, body = 200, {
                            "round": rnd,
                            "converged": True,
                            "unresolved_declines": 0,
                        }
                elif cmd == "verify-match":
                    non_acc = int(c.execute("SELECT COUNT(*) FROM organs WHERE status != 'ACCEPTED'").fetchone()[0])
                    b_ok = calls_used <= CALL_BUDGET and meta["budget_exceeded"] == "0"
                    status, body = 200, {
                        "match_run_id": MATCH_RUN_ID,
                        "rounds_completed": rnd,
                        "converged": converged,
                        "non_accepted_organs": non_acc,
                        "unresolved_declines": unresolved,
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                        "budget_ok": b_ok,
                        "ready_to_lock": bool(converged and non_acc == 0 and unresolved == 0 and b_ok),
                    }
                elif cmd == "lock-allocation":
                    non_acc = int(c.execute("SELECT COUNT(*) FROM organs WHERE status != 'ACCEPTED'").fetchone()[0])
                    if not converged or non_acc != 0 or unresolved != 0:
                        status, body = 400, {"error": "cannot_lock_before_convergence", "converged": converged, "non_accepted_organs": non_acc}
                    else:
                        org_rows = c.execute("SELECT organ_id, assigned_center, assigned_candidate FROM organs ORDER BY organ_id").fetchall()
                        assigns = {
                            r["organ_id"]: {"center_id": r["assigned_center"], "candidate_id": r["assigned_candidate"]}
                            for r in org_rows
                        }
                        dec_rows = c.execute(
                            "SELECT round_num, organ_id, declining_center, next_center, next_candidate FROM round_declines WHERE status='CASCADED' ORDER BY round_num, organ_id"
                        ).fetchall()
                        assign_str = ",".join(
                            f"{k}:{v['center_id']}:{v['candidate_id']}" for k, v in sorted(assigns.items())
                        )
                        payload = f"{MATCH_RUN_ID}|{rnd}|{assign_str}"
                        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                        self._set_meta(c, "locked", "1")
                        self._set_meta(c, "allocation_digest", digest)
                        status, body = 200, {
                            "match_run_id": MATCH_RUN_ID,
                            "rounds_completed": rnd,
                            "total_organs": len(assigns),
                            "declines_processed": [
                                {
                                    "round": r["round_num"],
                                    "organ_id": r["organ_id"],
                                    "declining_center": r["declining_center"],
                                    "cascaded_center": r["next_center"],
                                    "cascaded_candidate": r["next_candidate"],
                                }
                                for r in dec_rows
                            ],
                            "final_assignments": assigns,
                            "converged": True,
                            "allocation_digest": digest,
                        }
                else:
                    status, body = 400, {"error": "unknown_command", "cmd": cmd}

                c.commit()
                self._log(cmd, args, status, rnd, converged, calls_used, body)
                return status, body


def make_handler(store: OrganMatchStore):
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
                self._send(200, {"status": "ok", "match_run_id": MATCH_RUN_ID})
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path != "/cmd":
                self._send(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            code, resp = store.handle_cmd(str(req.get("cmd", "")), req.get("args") or {})
            self._send(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9006)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/organ_loop/allocation.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = OrganMatchStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
