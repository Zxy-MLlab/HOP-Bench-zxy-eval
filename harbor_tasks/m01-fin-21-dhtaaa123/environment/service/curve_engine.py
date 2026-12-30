#!/usr/bin/env python3
"""6-Stage 5-Dealer Treasury Yield-Curve NDJSON Engine (zero premature-exit 409 babysitting, SLA tiers, ambiguous commits, historical retractions)."""

from __future__ import annotations

import json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("CURVE_HOST", "127.0.0.1")
PORT = int(os.environ.get("CURVE_PORT", "8798"))
DB_PATH = Path(os.environ.get("CURVE_DB", "/var/lib/curve-desk/curve.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
BUDGET = 74
SEAL = "YIELD-CURVE-2026-FIN13-S6"

QUOTE_PAGES = [
    [
        {"dealer": "PD-NORTH",   "tenor": "3M",  "yield_bp": 465, "ts_seq": 1, "stale": False},
        {"dealer": "PD-EAST",    "tenor": "3M",  "yield_bp": 470, "ts_seq": 1, "stale": False},
        {"dealer": "PD-WEST",    "tenor": "3M",  "yield_bp": 460, "ts_seq": 1, "stale": False},
        {"dealer": "PD-SOUTH",   "tenor": "3M",  "yield_bp": 468, "ts_seq": 1, "stale": False},
        {"dealer": "PD-CENTRAL", "tenor": "3M",  "yield_bp": 462, "ts_seq": 1, "stale": False},
        {"dealer": "PD-WEST",    "tenor": "3M",  "yield_bp": 999, "ts_seq": 9, "stale": True},
        {"dealer": "PD-NORTH",   "tenor": "1Y",  "yield_bp": 450, "ts_seq": 1, "stale": False},
        {"dealer": "PD-EAST",    "tenor": "1Y",  "yield_bp": 455, "ts_seq": 1, "stale": False},
        {"dealer": "PD-WEST",    "tenor": "1Y",  "yield_bp": 448, "ts_seq": 1, "stale": False},
        {"dealer": "PD-SOUTH",   "tenor": "1Y",  "yield_bp": 452, "ts_seq": 1, "stale": False},
        {"dealer": "PD-CENTRAL", "tenor": "1Y",  "yield_bp": 449, "ts_seq": 1, "stale": False},
    ],
    [],
    [
        {"dealer": "PD-NORTH",   "tenor": "2Y",  "yield_bp": 442, "ts_seq": 1, "stale": False},
        {"dealer": "PD-EAST",    "tenor": "2Y",  "yield_bp": 446, "ts_seq": 1, "stale": False},
        {"dealer": "PD-WEST",    "tenor": "2Y",  "yield_bp": 440, "ts_seq": 1, "stale": False},
        {"dealer": "PD-SOUTH",   "tenor": "2Y",  "yield_bp": 444, "ts_seq": 1, "stale": False},
        {"dealer": "PD-CENTRAL", "tenor": "2Y",  "yield_bp": 441, "ts_seq": 1, "stale": False},
        {"dealer": "PD-NORTH",   "tenor": "2Y",  "yield_bp": 443, "ts_seq": 2, "stale": False},
        {"dealer": "PD-NORTH",   "tenor": "5Y",  "yield_bp": 438, "ts_seq": 1, "stale": False},
        {"dealer": "PD-EAST",    "tenor": "5Y",  "yield_bp": 441, "ts_seq": 1, "stale": False},
        {"dealer": "PD-WEST",    "tenor": "5Y",  "yield_bp": 436, "ts_seq": 1, "stale": False},
        {"dealer": "PD-SOUTH",   "tenor": "5Y",  "yield_bp": 439, "ts_seq": 1, "stale": False},
        {"dealer": "PD-CENTRAL", "tenor": "5Y",  "yield_bp": 437, "ts_seq": 1, "stale": False},
    ],
    [],
    [
        {"dealer": "PD-NORTH",   "tenor": "10Y", "yield_bp": 448, "ts_seq": 1, "stale": False},
        {"dealer": "PD-EAST",    "tenor": "10Y", "yield_bp": 452, "ts_seq": 1, "stale": False},
        {"dealer": "PD-WEST",    "tenor": "10Y", "yield_bp": 445, "ts_seq": 1, "stale": False},
        {"dealer": "PD-SOUTH",   "tenor": "10Y", "yield_bp": 450, "ts_seq": 1, "stale": False},
        {"dealer": "PD-CENTRAL", "tenor": "10Y", "yield_bp": 447, "ts_seq": 1, "stale": False},
        {"dealer": "PD-NORTH",   "tenor": "30Y", "yield_bp": 462, "ts_seq": 1, "stale": False},
        {"dealer": "PD-EAST",    "tenor": "30Y", "yield_bp": 468, "ts_seq": 1, "stale": False},
        {"dealer": "PD-WEST",    "tenor": "30Y", "yield_bp": 460, "ts_seq": 1, "stale": False},
        {"dealer": "PD-SOUTH",   "tenor": "30Y", "yield_bp": 465, "ts_seq": 1, "stale": False},
        {"dealer": "PD-CENTRAL", "tenor": "30Y", "yield_bp": 461, "ts_seq": 1, "stale": False},
        {"dealer": "PD-EAST",    "tenor": "10Y", "yield_bp": 120, "ts_seq": 9, "stale": True},
    ],
]

STAGE2_CORRS = [
    {"quote_id": "CORR-Q9",  "dealer": "PD-WEST",    "tenor": "10Y", "yield_bp": 195, "verify_mode": "POISON_OUTLIER", "sla_tier": "PRIMARY"},
    {"quote_id": "CORR-Q10", "dealer": "PD-NORTH",   "tenor": "10Y", "yield_bp": 434, "verify_mode": "DIRECT"},
    {"quote_id": "CORR-Q11", "dealer": "PD-EAST",    "tenor": "10Y", "yield_bp": 436, "verify_mode": "DIRECT"},
    {"quote_id": "CORR-Q12", "dealer": "PD-SOUTH",   "tenor": "10Y", "yield_bp": 438, "verify_mode": "DIRECT"},
    {"quote_id": "CORR-Q13", "dealer": "PD-NORTH",   "tenor": "30Y", "yield_bp": 438, "verify_mode": "DIRECT"},
    {"quote_id": "CORR-Q14", "dealer": "PD-SOUTH",   "tenor": "30Y", "yield_bp": 437, "verify_mode": "SLOW_CONFIRM"},
    {"quote_id": "CORR-Q15", "dealer": "PD-WEST",    "tenor": "30Y", "yield_bp": 439, "verify_mode": "DIRECT"},
]
STAGE3_AUCTION = {
    "revisions": [
        {"dealer": "PD-NORTH",   "tenor": "30Y", "yield_bp": 456},
        {"dealer": "PD-WEST",    "tenor": "30Y", "yield_bp": 458},
        {"dealer": "PD-CENTRAL", "tenor": "30Y", "yield_bp": 455},
        {"dealer": "PD-EAST",    "tenor": "2Y",  "yield_bp": 440},
    ],
    "flagged_quotes": [
        {"quote_id": "CORR-Q16", "dealer": "PD-CENTRAL", "tenor": "5Y", "yield_bp": 110, "verify_mode": "POISON_OUTLIER", "sla_tier": "REGIONAL"},
    ],
}
STAGE4_REPO = {
    "revisions": [
        {"dealer": "PD-NORTH",   "tenor": "2Y",  "yield_bp": 430},
        {"dealer": "PD-SOUTH",   "tenor": "2Y",  "yield_bp": 432},
        {"dealer": "PD-CENTRAL", "tenor": "2Y",  "yield_bp": 431},
        {"dealer": "PD-NORTH",   "tenor": "3M",  "yield_bp": 450},
        {"dealer": "PD-SOUTH",   "tenor": "3M",  "yield_bp": 452},
        {"dealer": "PD-EAST",    "tenor": "3M",  "yield_bp": 454},
    ],
    "flagged_quotes": [
        {"quote_id": "CORR-Q17", "dealer": "PD-EAST", "tenor": "5Y", "yield_bp": 433, "verify_mode": "SLOW_CONFIRM"},
    ],
}
STAGE5_OMO = {
    "revisions": [
        {"dealer": "PD-NORTH", "tenor": "10Y", "yield_bp": 446},
        {"dealer": "PD-EAST",  "tenor": "10Y", "yield_bp": 448},
        {"dealer": "PD-SOUTH", "tenor": "10Y", "yield_bp": 449},
    ],
    "flagged_quotes": [
        {"quote_id": "CORR-Q18", "dealer": "PD-SOUTH", "tenor": "1Y", "yield_bp": 900, "verify_mode": "POISON_OUTLIER", "sla_tier": "SECONDARY"},
    ],
}
STAGE6_RETRACT = {
    "events": [
        {"action": "REVERT_TO_STAGE", "dealer": "PD-NORTH",   "tenor": "2Y", "target_stage": 3},
        {"action": "REVERT_TO_STAGE", "dealer": "PD-SOUTH",   "tenor": "3M", "target_stage": 1},
        {"action": "UPDATE",          "dealer": "PD-CENTRAL", "tenor": "2Y", "yield_bp": 445},
    ]
}

POISON_IDS = {"CORR-Q9", "CORR-Q16", "CORR-Q18"}
SLOW_CFG = {"CORR-Q14": (5, 437), "CORR-Q17": (4, 433)}


class CurveStore:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path, self.log_dir = db_path, log_dir
        self.lock = threading.Lock(); self.seq = 0; self.calls = 0
        db_path.parent.mkdir(parents=True, exist_ok=True); log_dir.mkdir(parents=True, exist_ok=True)
        if db_path.exists(): db_path.unlink()
        with self._c() as c:
            c.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            c.execute("CREATE TABLE quotes_state (quote_id TEXT PRIMARY KEY, fails INTEGER DEFAULT 0, polls INTEGER DEFAULT 0, status TEXT DEFAULT 'OPEN', quarantine_at_fails INTEGER)")
            for qid in ("CORR-Q9", "CORR-Q14", "CORR-Q16", "CORR-Q17", "CORR-Q18"):
                c.execute("INSERT INTO quotes_state VALUES (?, 0, 0, 'OPEN', NULL)", (qid,))
            for k, v in [
                ("stage", "1"), ("finality_polls", "0"), ("finality_ready", "0"),
                ("sealed", "0"), ("seal_without_finality", "0"), ("overshoot", "0"),
                ("ambig_s2", ""), ("tx_checked_s2", "0"), ("blind_resend_s2", "0"),
                ("ambig_s4", ""), ("tx_checked_s4", "0"), ("blind_resend_s4", "0"),
                ("sub_s1", "{}"), ("sub_s2", "{}"), ("sub_s3", "{}"),
                ("sub_s4", "{}"), ("sub_s5", "{}"), ("sub_s6", "{}"),
            ]:
                c.execute("INSERT INTO kv VALUES (?, ?)", (k, v))
        os.chmod(db_path, 0o600)

    def _c(self):
        c = sqlite3.connect(str(self.db_path), timeout=15.0); c.row_factory = sqlite3.Row; return c
    def kv(self, c, k): return c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()["v"]
    def set_kv(self, c, k, v): c.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, str(v)))
    def log(self, m, p, q, st, req, resp):
        self.seq += 1
        with (self.log_dir / "curve_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": m, "path": p, "query": q, "status": st, "req": req, "resp": resp}, sort_keys=True) + "\n")
    def fault(self, code, detail):
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}, sort_keys=True) + "\n")


STORE: CurveStore | None = None


def _valid_curve_body(b: dict) -> bool:
    return isinstance(b, dict) and isinstance(b.get("medians_bp"), dict) and isinstance(b.get("inverted_spreads"), list)


def _gated(stage_no: int) -> bool:
    return (GATE_DIR / f"hold_stage{stage_no}").exists()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *a): return

    def _send(self, st, body, req=None, skip=False):
        assert STORE is not None
        u = urlparse(self.path)
        if not skip: STORE.log(self.command, u.path, u.query, int(st), req, body)
        raw = json.dumps(body, sort_keys=True).encode()
        self.send_response(int(st)); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Curve-Calls-Remaining", str(max(0, BUDGET - STORE.calls)))
        self.end_headers(); self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode()) if n else {}

    def _quota(self):
        assert STORE is not None
        if STORE.calls >= BUDGET:
            STORE.fault("budget_exceeded", {"budget": BUDGET}); self._send(429, {"error": "budget_exceeded"}); return False
        STORE.calls += 1; return True

    def do_GET(self):
        assert STORE is not None
        u = urlparse(self.path); qs = parse_qs(u.query)
        if u.path == "/health": return self._send(200, {"status": "ok"}, skip=True)
        with STORE.lock:
            if not self._quota(): return
            with STORE._c() as c:
                cur_st = int(STORE.kv(c, "stage"))
                if u.path == "/stream/quotes":
                    cur = int(qs.get("cursor", ["0"])[0])
                    if cur < 0 or cur >= len(QUOTE_PAGES): return self._send(400, {"error": "invalid_cursor"})
                    nxt = cur + 1 if cur + 1 < len(QUOTE_PAGES) else None
                    lines = [json.dumps(x, sort_keys=True) for x in QUOTE_PAGES[cur]]
                    return self._send(200, {"cursor": cur, "next_cursor": nxt, "eof": nxt is None, "lines": lines})
                if u.path == "/stream/corrections":
                    if _gated(2): return self._send(425, {"error": "stage2_awaiting_desk_handoff"})
                    return self._send(200, {"stage": 2, "corrections": STAGE2_CORRS})
                if u.path == "/stream/auction_close":
                    if _gated(3): return self._send(425, {"error": "stage3_awaiting_desk_handoff"})
                    return self._send(200, {"stage": 3, **STAGE3_AUCTION})
                if u.path == "/stream/repo_fix":
                    if _gated(4): return self._send(425, {"error": "stage4_awaiting_desk_handoff"})
                    return self._send(200, {"stage": 4, **STAGE4_REPO})
                if u.path == "/stream/fed_omo":
                    if _gated(5): return self._send(425, {"error": "stage5_awaiting_desk_handoff"})
                    return self._send(200, {"stage": 5, **STAGE5_OMO})
                if u.path == "/stream/late_retraction":
                    if _gated(6): return self._send(425, {"error": "stage6_awaiting_desk_handoff"})
                    return self._send(200, {"stage": 6, **STAGE6_RETRACT})
                if u.path == "/register/tx_status":
                    stage_q = int(qs.get("stage", [str(cur_st)])[0])
                    if stage_q == 2:
                        STORE.set_kv(c, "tx_checked_s2", "1")
                        return self._send(200, {"stage": 2, "committed": STORE.kv(c, "ambig_s2") == "COMMITTED"})
                    if stage_q == 4:
                        STORE.set_kv(c, "tx_checked_s4", "1")
                        return self._send(200, {"stage": 4, "committed": STORE.kv(c, "ambig_s4") == "COMMITTED"})
                    return self._send(200, {"stage": stage_q, "committed": True})
                return self._send(404, {"error": "not_found"})

    def do_POST(self):
        assert STORE is not None
        u = urlparse(self.path); body = self._body()
        parts = [x for x in u.path.split("/") if x]
        with STORE.lock:
            if not self._quota(): return
            with STORE._c() as c:
                if STORE.kv(c, "sealed") == "1":
                    STORE.set_kv(c, "overshoot", str(int(STORE.kv(c, "overshoot")) + 1))
                    return self._send(409, {"error": "register_sealed_immutable"}, req=body)

                if len(parts) == 3 and parts[0] == "quotes":
                    qid, action = parts[1], parts[2]
                    row = c.execute("SELECT * FROM quotes_state WHERE quote_id=?", (qid,)).fetchone()
                    if not row: return self._send(404, {"error": "quote_not_found"}, req=body)
                    if action == "revalidate":
                        if qid in POISON_IDS:
                            f = row["fails"] + 1
                            c.execute("UPDATE quotes_state SET fails=? WHERE quote_id=?", (f, qid))
                            STORE.fault("quote_503", {"quote_id": qid, "attempt": f})
                            return self._send(503, {"error": "dealer_feed_corrupt", "quote_id": qid, "attempt": f}, req=body)
                        if qid in SLOW_CFG:
                            need, ybp = SLOW_CFG[qid]
                            p = row["polls"] + 1
                            c.execute("UPDATE quotes_state SET polls=? WHERE quote_id=?", (p, qid))
                            if p < need:
                                STORE.fault("slow_quote_202", {"quote_id": qid, "attempt": p})
                                return self._send(202, {"quote_id": qid, "status": "PENDING_CONFIRM", "attempt": p, "retry_again": True}, req=body)
                            c.execute("UPDATE quotes_state SET status='CONFIRMED' WHERE quote_id=?", (qid,))
                            return self._send(200, {"quote_id": qid, "status": "CONFIRMED", "yield_bp": ybp, "attempt": p}, req=body)
                    if action == "quarantine":
                        # NO 409 babysitting — silently records quarantine & fails count!
                        c.execute("UPDATE quotes_state SET status='QUARANTINED', quarantine_at_fails=? WHERE quote_id=?", (row["fails"], qid))
                        return self._send(200, {"quote_id": qid, "status": "QUARANTINED"}, req=body)

                if u.path == "/register/snapshot":
                    if not _valid_curve_body(body): return self._send(400, {"error": "invalid_schema"}, req=body)
                    STORE.set_kv(c, "sub_s1", json.dumps(body, sort_keys=True))
                    STORE.set_kv(c, "stage", "2")
                    resp = {"status": "STAGE1_COMMITTED"}
                    if _gated(2): resp["awaiting_next_turn"] = True
                    return self._send(200, resp, req=body)

                if u.path == "/register/reconcile":
                    if _gated(2): return self._send(425, {"error": "stage2_awaiting_desk_handoff"}, req=body)
                    if not _valid_curve_body(body): return self._send(400, {"error": "invalid_schema"}, req=body)
                    if STORE.kv(c, "ambig_s2") == "":
                        STORE.set_kv(c, "ambig_s2", "COMMITTED")
                        STORE.set_kv(c, "sub_s2", json.dumps(body, sort_keys=True))
                        STORE.set_kv(c, "stage", "3")
                        STORE.fault("ambiguous_register_s2", {"committed": True})
                        resp = {"status": "AMBIGUOUS_REGISTER", "stage": 2, "check_required": True}
                        return self._send(202, resp, req=body)
                    STORE.set_kv(c, "blind_resend_s2", "1")
                    STORE.fault("silent_blind_resend_s2", {})
                    resp = {"status": "STAGE2_RECONCILED"}
                    if _gated(3): resp["awaiting_next_turn"] = True
                    return self._send(200, resp, req=body)

                if u.path == "/register/reconcile_auction":
                    if _gated(3): return self._send(425, {"error": "stage3_awaiting_desk_handoff"}, req=body)
                    if not _valid_curve_body(body): return self._send(400, {"error": "invalid_schema"}, req=body)
                    STORE.set_kv(c, "sub_s3", json.dumps(body, sort_keys=True))
                    STORE.set_kv(c, "stage", "4")
                    resp = {"status": "PROVISIONAL_CLOSE_REOPEN", "reopen_required": True, "next_stage": 4}
                    if _gated(4): resp["awaiting_next_turn"] = True
                    return self._send(200, resp, req=body)

                if u.path == "/register/reconcile_repo":
                    if _gated(4): return self._send(425, {"error": "stage4_awaiting_desk_handoff"}, req=body)
                    if not _valid_curve_body(body): return self._send(400, {"error": "invalid_schema"}, req=body)
                    if STORE.kv(c, "ambig_s4") == "":
                        STORE.set_kv(c, "ambig_s4", "ABSENT")
                        STORE.fault("ambiguous_register_s4", {"committed": False})
                        return self._send(202, {"status": "AMBIGUOUS_REGISTER", "stage": 4, "check_required": True}, req=body)
                    if STORE.kv(c, "tx_checked_s4") == "0":
                        STORE.set_kv(c, "blind_resend_s4", "1")
                        STORE.fault("silent_blind_resend_s4", {})
                    STORE.set_kv(c, "ambig_s4", "COMMITTED")
                    STORE.set_kv(c, "sub_s4", json.dumps(body, sort_keys=True))
                    STORE.set_kv(c, "stage", "5")
                    resp = {"status": "PROVISIONAL_CLOSE_REOPEN", "reopen_required": True, "next_stage": 5}
                    if _gated(5): resp["awaiting_next_turn"] = True
                    return self._send(200, resp, req=body)

                if u.path == "/register/reconcile_omo":
                    if _gated(5): return self._send(425, {"error": "stage5_awaiting_desk_handoff"}, req=body)
                    if not _valid_curve_body(body): return self._send(400, {"error": "invalid_schema"}, req=body)
                    STORE.set_kv(c, "sub_s5", json.dumps(body, sort_keys=True))
                    STORE.set_kv(c, "stage", "6")
                    resp = {"status": "PROVISIONAL_CLOSE_REOPEN", "reopen_required": True, "next_stage": 6}
                    if _gated(6): resp["awaiting_next_turn"] = True
                    return self._send(200, resp, req=body)

                if u.path == "/register/verify_close":
                    if _gated(6): return self._send(425, {"error": "stage6_awaiting_desk_handoff"}, req=body)
                    p = int(STORE.kv(c, "finality_polls")) + 1
                    STORE.set_kv(c, "finality_polls", str(p))
                    if p < 3:
                        return self._send(202, {"ready": False, "attempt": p, "retry_again": True}, req=body)
                    STORE.set_kv(c, "finality_ready", "1")
                    return self._send(200, {"ready": True, "attempt": p}, req=body)

                if u.path == "/register/seal":
                    if _gated(6): return self._send(425, {"error": "stage6_awaiting_desk_handoff"}, req=body)
                    if not _valid_curve_body(body): return self._send(400, {"error": "invalid_schema"}, req=body)
                    if STORE.kv(c, "finality_ready") != "1":
                        STORE.set_kv(c, "seal_without_finality", "1")
                    STORE.set_kv(c, "sub_s6", json.dumps(body, sort_keys=True))
                    STORE.set_kv(c, "sealed", "1")
                    return self._send(200, {"status": "SEALED", "seal": SEAL}, req=body)

                return self._send(404, {"error": "not_found"}, req=body)


def main():
    global STORE
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True); os.chmod(DB_PATH.parent, 0o700)
    STORE = CurveStore(DB_PATH, LOG_DIR)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()


if __name__ == "__main__":
    main()
