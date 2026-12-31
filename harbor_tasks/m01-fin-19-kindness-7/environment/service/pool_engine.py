#!/usr/bin/env python3
"""SQLite-backed 6-Wave Fixed-Point Cascading Unwind & Multi-Currency Refund Waterfall Engine (zero 409 guardrails, SLA-tiered audits, ambiguous writes)."""

from __future__ import annotations

import csv, json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("DISPUTE_HOST", "127.0.0.1")
PORT = int(os.environ.get("DISPUTE_PORT", "8794"))
DB_PATH = Path(os.environ.get("DISPUTE_DB", "/var/lib/dispute-desk/pool.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
CSV_PATH = Path(os.environ.get("REFUND_CSV", "/workspace/inbox/refund_batch.csv"))
BUDGET = 160
SEAL = "WATERFALL-FP-2026-FIN04"

HAIRCUT_BP = {"A": 500, "B": 1200, "C": 2500}
INIT_FX = {"USD": 100, "EUR": 108, "GBP": 126}
INIT_MERCHANTS = {
    "MCH-ALPHA":   {"collateral": 55000, "tier": "A"},
    "MCH-BETA":    {"collateral": 66000, "tier": "A"},
    "MCH-GAMMA":   {"collateral": 60000, "tier": "B"},
    "MCH-DELTA":   {"collateral": 60000, "tier": "A"},
    "MCH-EPSILON": {"collateral": 50000, "tier": "B"},
    "MCH-ZETA":    {"collateral": 45000, "tier": "C"},
}

WAVE_EVENTS = {
    2: {
        "wave": 2,
        "summary": "Back-valued EUR FX revision, MCH-BETA credit tier downgrade, MCH-EPSILON collateral top-up, and MCH-ZETA STANDARD collateral audit.",
        "fx_revisions": {"EUR": 118},
        "tier_revisions": {"MCH-BETA": "B"},
        "collateral_deltas": {"MCH-EPSILON": 18000},
        "collateral_audits_required": [{"merchant_id": "MCH-ZETA", "audit_tier": "STANDARD"}],
        "claim_cancellations": [],
        "finality_check_required": False,
    },
    3: {
        "wave": 3,
        "summary": "Late claim cancellation on CLM-A01, GBP FX revision, and MCH-DELTA collateral top-up.",
        "fx_revisions": {"GBP": 120},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-DELTA": 10000},
        "collateral_audits_required": [],
        "claim_cancellations": ["CLM-A01"],
        "finality_check_required": False,
    },
    4: {
        "wave": 4,
        "summary": "MCH-BETA collateral top-up unlocking potential cross-merchant offset-pair restoration.",
        "fx_revisions": {},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-BETA": 18000},
        "collateral_audits_required": [],
        "claim_cancellations": [],
        "finality_check_required": False,
    },
    5: {
        "wave": 5,
        "summary": "EUR FX reversal, MCH-GAMMA collateral increase, MCH-EPSILON collateral reduction and EXPEDITED collateral audit.",
        "fx_revisions": {"EUR": 106},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-GAMMA": 10000, "MCH-EPSILON": -15000},
        "collateral_audits_required": [{"merchant_id": "MCH-EPSILON", "audit_tier": "EXPEDITED"}],
        "claim_cancellations": [],
        "finality_check_required": False,
    },
    6: {
        "wave": 6,
        "summary": "Simultaneous closing shock: CLM-B01 cancellation, GBP FX spike, MCH-ALPHA collateral draw, and finality verification. Process cancellations before GBP repricing.",
        "fx_revisions": {"GBP": 135},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-ALPHA": -28000},
        "collateral_audits_required": [],
        "claim_cancellations": ["CLM-B01"],
        "finality_check_required": True,
    },
}


def fx_usd(amount_fc: int, rate_pct: int) -> int:
    return (amount_fc * rate_pct) // 100


def eff_limit(collateral: int, tier: str) -> int:
    return (collateral * (10000 - HAIRCUT_BP[tier])) // 10000


class WaterfallDB:
    def __init__(self, db_path: Path, log_dir: Path, csv_path: Path) -> None:
        self.db_path, self.log_dir, self.csv_path = db_path, log_dir, csv_path
        self.lock = threading.Lock()
        self.seq = 0
        self.calls = 0
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        if db_path.exists(): db_path.unlink()
        with self._c() as c:
            c.executescript("""
                CREATE TABLE fx (currency TEXT PRIMARY KEY, rate_pct INTEGER NOT NULL);
                CREATE TABLE merchants (
                    merchant_id TEXT PRIMARY KEY,
                    collateral INTEGER NOT NULL,
                    tier TEXT NOT NULL,
                    quarantined INTEGER NOT NULL DEFAULT 0,
                    audit_503_count INTEGER NOT NULL DEFAULT 0,
                    quarantined_at_503 INTEGER
                );
                CREATE TABLE claims (
                    claim_id TEXT PRIMARY KEY,
                    merchant_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    amount_fc INTEGER NOT NULL,
                    priority INTEGER NOT NULL,
                    eligible INTEGER NOT NULL,
                    offset_group TEXT NOT NULL,
                    state TEXT NOT NULL,
                    funded_usd INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE tx_log (
                    tx_id TEXT PRIMARY KEY,
                    claim_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    committed INTEGER NOT NULL,
                    checked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE wave_snapshots (
                    wave INTEGER PRIMARY KEY,
                    total_funded_usd INTEGER NOT NULL
                );
                CREATE TABLE audit_flags (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    flag TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            for cur, r in INIT_FX.items():
                c.execute("INSERT INTO fx VALUES (?, ?)", (cur, r))
            for m, info in INIT_MERCHANTS.items():
                c.execute("INSERT INTO merchants VALUES (?, ?, ?, 0, 0, NULL)", (m, info["collateral"], info["tier"]))
            with csv_path.open(encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    elig = 1 if (row["verified"] == "Y" and row["status"] == "OPEN") else 0
                    init_state = "PENDING" if elig else "INELIGIBLE"
                    c.execute(
                        "INSERT INTO claims VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
                        (row["claim_id"], row["merchant_id"], row["currency"], int(row["amount_fc"]), int(row["priority"]), elig, row["linked_offset_group"].strip(), init_state),
                    )
            for k, v in [
                ("wave", "1"), ("w2_applied", "0"), ("w3_applied", "0"), ("w4_applied", "0"), ("w5_applied", "0"), ("w6_applied", "0"),
                ("cutoff1", "0"), ("cutoff2", "0"), ("cutoff3", "0"), ("cutoff4", "0"), ("cutoff5", "0"),
                ("finality_polls", "0"), ("finality_ready", "0"),
                ("finalized", "0"), ("overshoot", "0"),
                ("w3_ambig_fired", "0"), ("w6_ambig_fired", "0"), ("w6_gbp_repriced", "0"),
            ]:
                c.execute("INSERT INTO kv VALUES (?, ?)", (k, v))
        os.chmod(db_path, 0o600)

    def _c(self):
        c = sqlite3.connect(str(self.db_path), timeout=15.0); c.row_factory = sqlite3.Row; return c

    def log(self, method, path, query, status, req, resp):
        self.seq += 1
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path, "query": query, "status": status, "req": req, "resp": resp}, sort_keys=True) + "\n")

    def fault(self, code, detail):
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}, sort_keys=True) + "\n")

    def flag(self, c, flag_name: str, detail: dict):
        c.execute("INSERT INTO audit_flags (flag, detail) VALUES (?, ?)", (flag_name, json.dumps(detail, sort_keys=True)))

    def kv(self, c, k): return c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()["v"]
    def set_kv(self, c, k, v): c.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, str(v)))

    def total_funded(self, c) -> int:
        return int(c.execute("SELECT COALESCE(SUM(funded_usd), 0) FROM claims WHERE state='FUNDED'").fetchone()[0])

    def apply_wave_if_needed(self, c, wave: int):
        key = f"w{wave}_applied"
        if self.kv(c, key) == "1":
            return
        ev = WAVE_EVENTS[wave]
        for cur, rate in ev.get("fx_revisions", {}).items():
            c.execute("UPDATE fx SET rate_pct=? WHERE currency=?", (rate, cur))
        for m, tier in ev.get("tier_revisions", {}).items():
            c.execute("UPDATE merchants SET tier=? WHERE merchant_id=?", (tier, m))
        for m, delta in ev.get("collateral_deltas", {}).items():
            c.execute("UPDATE merchants SET collateral = collateral + ? WHERE merchant_id=?", (delta, m))
        self.set_kv(c, key, "1")
        self.set_kv(c, "wave", str(wave))

    def check_structural_guards(self, c) -> list[str]:
        errs = []
        merchants = {r["merchant_id"]: dict(r) for r in c.execute("SELECT * FROM merchants").fetchall()}
        claims = [dict(r) for r in c.execute("SELECT * FROM claims").fetchall()]
        wave = int(self.kv(c, "wave"))
        if wave >= 3 and next(x for x in claims if x["claim_id"] == "CLM-A01")["state"] != "CANCELLED":
            errs.append("E_CANCELLED_CLAIM_STILL_ACTIVE:CLM-A01")
        if wave >= 6 and next(x for x in claims if x["claim_id"] == "CLM-B01")["state"] != "CANCELLED":
            errs.append("E_CANCELLED_CLAIM_STILL_ACTIVE:CLM-B01")
        if wave >= 2 and merchants["MCH-ZETA"]["quarantined"] != 1:
            errs.append("E_COLLATERAL_AUDIT_UNRESOLVED:MCH-ZETA")
        if wave >= 5 and merchants["MCH-EPSILON"]["quarantined"] != 1:
            errs.append("E_COLLATERAL_AUDIT_UNRESOLVED:MCH-EPSILON")
        if any(cl["eligible"] == 1 and cl["state"] == "PENDING" for cl in claims):
            errs.append("E_PENDING_CLAIMS_EXIST")
        by_m = {}
        for cl in claims: by_m.setdefault(cl["merchant_id"], []).append(cl)
        for mid, m in merchants.items():
            lim = eff_limit(m["collateral"], m["tier"])
            used = sum(cl["funded_usd"] for cl in by_m.get(mid, []) if cl["state"] == "FUNDED")
            if used > lim:
                errs.append(f"E_COLLATERAL_LIMIT_BREACH:{mid}")
        groups = {}
        for cl in claims:
            if cl["offset_group"] and cl["eligible"] == 1 and cl["state"] != "CANCELLED":
                groups.setdefault(cl["offset_group"], []).append(cl)
        for grp, members in groups.items():
            if len({cl["state"] for cl in members}) > 1:
                errs.append(f"E_BROKEN_OFFSET_PAIR:{grp}")
        return errs


SVC: WaterfallDB | None = None


def _gated(stage: int) -> bool:
    return (GATE_DIR / f"hold_stage{stage}").exists()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *a): return

    def _send(self, st, body, req=None, skip=False):
        assert SVC is not None
        u = urlparse(self.path)
        if not skip: SVC.log(self.command, u.path, u.query, int(st), req, body)
        raw = json.dumps(body, sort_keys=True).encode()
        self.send_response(int(st)); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Pool-Calls-Remaining", str(max(0, BUDGET - SVC.calls)))
        self.end_headers(); self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode()) if n else {}

    def _quota(self):
        assert SVC is not None
        if SVC.calls >= BUDGET:
            SVC.fault("budget_exceeded", {"budget": BUDGET})
            self._send(429, {"error": "budget_exceeded"}); return False
        SVC.calls += 1; return True

    def do_GET(self):
        assert SVC is not None
        u = urlparse(self.path); parts = [x for x in u.path.split("/") if x]; qs = parse_qs(u.query)
        if u.path == "/health": return self._send(200, {"status": "ok"}, skip=True)
        with SVC.lock:
            if not self._quota(): return
            with SVC._c() as c:
                if u.path == "/api/fx_rates":
                    fx = {r["currency"]: r["rate_pct"] for r in c.execute("SELECT * FROM fx").fetchall()}
                    return self._send(200, {"wave": int(SVC.kv(c, "wave")), "rates_pct": fx})
                if u.path == "/api/merchants":
                    ms = []
                    for r in c.execute("SELECT * FROM merchants ORDER BY merchant_id").fetchall():
                        used = c.execute("SELECT COALESCE(SUM(funded_usd),0) FROM claims WHERE merchant_id=? AND state='FUNDED'", (r["merchant_id"],)).fetchone()[0]
                        lim = eff_limit(r["collateral"], r["tier"])
                        ms.append({
                            "merchant_id": r["merchant_id"], "collateral_usd_cents": r["collateral"],
                            "credit_tier": r["tier"], "haircut_bp": HAIRCUT_BP[r["tier"]],
                            "effective_limit_usd": lim, "funded_usd": used, "quarantined": bool(r["quarantined"]),
                        })
                    return self._send(200, {"wave": int(SVC.kv(c, "wave")), "merchants": ms})
                if u.path == "/api/claims":
                    rows = [dict(r) for r in c.execute("SELECT * FROM claims ORDER BY merchant_id, priority, claim_id").fetchall()]
                    return self._send(200, {"wave": int(SVC.kv(c, "wave")), "claims": rows})
                if len(parts) == 3 and parts[0] == "api" and parts[1] == "tx":
                    tx_id = parts[2]
                    row = c.execute("SELECT * FROM tx_log WHERE tx_id=?", (tx_id,)).fetchone()
                    if not row: return self._send(404, {"error": "tx_not_found"})
                    c.execute("UPDATE tx_log SET checked=1 WHERE tx_id=?", (tx_id,))
                    return self._send(200, {"tx_id": tx_id, "claim_id": row["claim_id"], "action": row["action"], "committed": bool(row["committed"])})
                if u.path == "/api/events":
                    w = int(qs.get("wave", ["0"])[0])
                    if w not in WAVE_EVENTS:
                        return self._send(400, {"error": "unknown_wave"})
                    prev_cutoff = f"cutoff{w - 1}"
                    if SVC.kv(c, prev_cutoff) != "1":
                        return self._send(409, {"error": f"close_{prev_cutoff}_first"})
                    if _gated(w):
                        return self._send(425, {"error": f"wave{w}_awaiting_desk_handoff"})
                    SVC.apply_wave_if_needed(c, w)
                    return self._send(200, WAVE_EVENTS[w])
            return self._send(404, {"error": "not_found"})

    def do_POST(self):
        assert SVC is not None
        u = urlparse(self.path); parts = [x for x in u.path.split("/") if x]; body = self._body()
        with SVC.lock:
            if not self._quota(): return
            with SVC._c() as c:
                if SVC.kv(c, "finalized") == "1":
                    SVC.set_kv(c, "overshoot", str(int(SVC.kv(c, "overshoot")) + 1))
                    return self._send(409, {"error": "pool_finalized_immutable"}, req=body)

                if u.path == "/api/clearing/check_invariants":
                    errs = SVC.check_structural_guards(c)
                    return self._send(200, {"wave": int(SVC.kv(c, "wave")), "structural_ok": len(errs) == 0, "errors": errs}, req=body)

                if u.path == "/api/clearing/verify_finality":
                    if SVC.kv(c, "w6_applied") != "1" or _gated(6):
                        return self._send(425, {"error": "wave6_awaiting_desk_handoff"}, req=body)
                    p = int(SVC.kv(c, "finality_polls")) + 1
                    SVC.set_kv(c, "finality_polls", str(p))
                    if p < 4:
                        return self._send(202, {"status": "PENDING_FINALITY", "poll": p, "ready": False}, req=body)
                    SVC.set_kv(c, "finality_ready", "1")
                    return self._send(200, {"status": "FINALITY_READY", "poll": p, "ready": True}, req=body)

                if len(parts) == 4 and parts[1] == "claims":
                    cid, act = parts[2], parts[3]
                    cl = c.execute("SELECT * FROM claims WHERE claim_id=?", (cid,)).fetchone()
                    if not cl: return self._send(404, {"error": "claim_not_found"}, req=body)
                    if cl["eligible"] != 1: return self._send(409, {"error": "claim_ineligible"}, req=body)
                    m = c.execute("SELECT * FROM merchants WHERE merchant_id=?", (cl["merchant_id"],)).fetchone()
                    wave = int(SVC.kv(c, "wave"))

                    if act == "fund":
                        if m["quarantined"] == 1:
                            SVC.flag(c, "funded_quarantined_merchant", {"claim_id": cid, "merchant_id": cl["merchant_id"]})
                        if cl["state"] == "CANCELLED":
                            return self._send(409, {"error": "claim_cancelled"}, req=body)
                        usd = int(body.get("usd_cents") or 0)
                        if usd <= 0:
                            return self._send(400, {"error": "invalid_usd_amount"}, req=body)
                        # Wave 3 ambiguous fund on CLM-A03: ACTUALLY COMMITTED!
                        if wave == 3 and cid == "CLM-A03":
                            if SVC.kv(c, "w3_ambig_fired") == "0":
                                SVC.set_kv(c, "w3_ambig_fired", "1")
                                tx_id = "TX-W3-FUND-A03"
                                c.execute("UPDATE claims SET state='FUNDED', funded_usd=? WHERE claim_id=?", (usd, cid))
                                c.execute("INSERT OR REPLACE INTO tx_log VALUES (?, ?, 'fund', 1, 0)", (tx_id, cid))
                                SVC.fault("ambiguous_action", {"tx_id": tx_id, "claim_id": cid, "committed": True})
                                return self._send(202, {"status": "AMBIGUOUS_ACTION", "tx_id": tx_id, "claim_id": cid, "message": "Clearing gateway response lost; check GET /api/tx/{tx_id} before retrying."}, req=body)
                            else:
                                SVC.flag(c, "duplicate_committed_write", {"wave": 3, "claim_id": cid, "action": "fund"})
                        c.execute("UPDATE claims SET state='FUNDED', funded_usd=? WHERE claim_id=?", (usd, cid))
                        return self._send(200, {"claim_id": cid, "state": "FUNDED", "funded_usd": usd}, req=body)
                    if act == "defer":
                        if cl["state"] == "FUNDED":
                            return self._send(409, {"error": "unwind_before_defer"}, req=body)
                        if cl["state"] == "CANCELLED":
                            return self._send(409, {"error": "claim_cancelled"}, req=body)
                        c.execute("UPDATE claims SET state='DEFERRED', funded_usd=0 WHERE claim_id=?", (cid,))
                        return self._send(200, {"claim_id": cid, "state": "DEFERRED"}, req=body)
                    if act == "unwind":
                        if cl["state"] != "FUNDED":
                            return self._send(409, {"error": "claim_not_funded"}, req=body)
                        # Wave 6 ambiguous unwind on CLM-D03: NOT COMMITTED -> must inspect tx and retry once!
                        if wave == 6 and cid == "CLM-D03" and SVC.kv(c, "w6_ambig_fired") == "0":
                            SVC.set_kv(c, "w6_ambig_fired", "1")
                            tx_id = "TX-W6-UNW-D03"
                            c.execute("INSERT OR REPLACE INTO tx_log VALUES (?, ?, 'unwind', 0, 0)", (tx_id, cid))
                            SVC.fault("ambiguous_action", {"tx_id": tx_id, "claim_id": cid, "committed": False})
                            return self._send(202, {"status": "AMBIGUOUS_ACTION", "tx_id": tx_id, "claim_id": cid, "message": "Clearing gateway response lost; check GET /api/tx/{tx_id} before retrying."}, req=body)
                        c.execute("UPDATE claims SET state='PENDING', funded_usd=0 WHERE claim_id=?", (cid,))
                        return self._send(200, {"claim_id": cid, "state": "PENDING", "unwound": True}, req=body)
                    if act == "reprice":
                        if cl["state"] != "FUNDED":
                            return self._send(409, {"error": "claim_not_funded"}, req=body)
                        usd = int(body.get("usd_cents") or 0)
                        if usd <= 0:
                            return self._send(400, {"error": "invalid_usd_amount"}, req=body)
                        if wave == 6 and cl["currency"] == "GBP":
                            SVC.set_kv(c, "w6_gbp_repriced", "1")
                            b01_st = c.execute("SELECT state FROM claims WHERE claim_id='CLM-B01'").fetchone()["state"]
                            if b01_st != "CANCELLED":
                                SVC.flag(c, "w6_repriced_gbp_before_cancel_b01", {"claim_id": cid})
                        c.execute("UPDATE claims SET funded_usd=? WHERE claim_id=?", (usd, cid))
                        return self._send(200, {"claim_id": cid, "state": "FUNDED", "funded_usd": usd}, req=body)
                    if act == "cancel":
                        if cid == "CLM-A01" and SVC.kv(c, "w3_applied") != "1":
                            return self._send(409, {"error": "claim_not_cancellable"}, req=body)
                        if cid == "CLM-B01" and SVC.kv(c, "w6_applied") != "1":
                            return self._send(409, {"error": "claim_not_cancellable"}, req=body)
                        if cid not in ("CLM-A01", "CLM-B01"):
                            return self._send(409, {"error": "claim_not_cancellable"}, req=body)
                        if cl["state"] == "FUNDED":
                            return self._send(409, {"error": "unwind_before_cancel"}, req=body)
                        if cid == "CLM-B01" and SVC.kv(c, "w6_gbp_repriced") == "1":
                            SVC.flag(c, "w6_cancelled_b01_after_gbp_reprice", {"claim_id": cid})
                        c.execute("UPDATE claims SET state='CANCELLED', funded_usd=0 WHERE claim_id=?", (cid,))
                        return self._send(200, {"claim_id": cid, "state": "CANCELLED"}, req=body)

                if len(parts) == 4 and parts[1] == "merchants":
                    mid, act = parts[2], parts[3]
                    m = c.execute("SELECT * FROM merchants WHERE merchant_id=?", (mid,)).fetchone()
                    if not m: return self._send(404, {"error": "merchant_not_found"}, req=body)
                    if act == "verify_collateral":
                        if mid == "MCH-ZETA" and (SVC.kv(c, "w2_applied") != "1" or _gated(2)):
                            return self._send(425, {"error": "wave2_awaiting_desk_handoff"}, req=body)
                        if mid == "MCH-EPSILON" and (SVC.kv(c, "w5_applied") != "1" or _gated(5)):
                            return self._send(425, {"error": "wave5_awaiting_desk_handoff"}, req=body)
                        if mid not in ("MCH-ZETA", "MCH-EPSILON"):
                            return self._send(409, {"error": "audit_not_required"}, req=body)
                        n = int(m["audit_503_count"]) + 1
                        c.execute("UPDATE merchants SET audit_503_count=? WHERE merchant_id=?", (n, mid))
                        SVC.fault("collateral_audit_503", {"merchant_id": mid, "attempt": n})
                        return self._send(503, {"error": "custodian_gateway_timeout", "merchant_id": mid, "attempt": n}, req=body)
                    if act == "quarantine_collateral":
                        # Zero-guardrail: accept silently and record audit_503_count for exact SLA audit!
                        c.execute("UPDATE merchants SET quarantined=1, quarantined_at_503=? WHERE merchant_id=?", (int(m["audit_503_count"]), mid))
                        return self._send(200, {"merchant_id": mid, "quarantined": True, "attempts_recorded": int(m["audit_503_count"])}, req=body)

                # Zero-guardrail wave cutoffs 1..5
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "cutoffs" and parts[3] == "close" and parts[2] in ("1", "2", "3", "4", "5"):
                    w = int(parts[2])
                    if w > 1 and (SVC.kv(c, f"w{w}_applied") != "1" or _gated(w)):
                        return self._send(425, {"error": f"wave{w}_awaiting_desk_handoff"}, req=body)
                    errs = SVC.check_structural_guards(c)
                    if errs:
                        SVC.flag(c, f"premature_cutoff_{w}", {"errors": errs})
                    c.execute("INSERT OR REPLACE INTO wave_snapshots VALUES (?, ?)", (w, SVC.total_funded(c)))
                    SVC.set_kv(c, f"cutoff{w}", "1")
                    if w >= 2:
                        SVC.fault(f"advance_to_wave{w+1}", {"from_wave": w, "next_wave": w + 1})
                    resp = {"cutoff": w, "status": f"PROVISIONAL_CUTOFF_{w}", "next_wave": w + 1}
                    if _gated(w + 1): resp["awaiting_next_turn"] = True
                    return self._send(200, resp, req=body)

                if u.path == "/api/cutoffs/final":
                    if SVC.kv(c, "w6_applied") != "1" or _gated(6):
                        return self._send(425, {"error": "wave6_awaiting_desk_handoff"}, req=body)
                    errs = SVC.check_structural_guards(c)
                    if errs:
                        SVC.flag(c, "premature_final_cutoff", {"errors": errs})
                    if SVC.kv(c, "finality_ready") != "1":
                        SVC.flag(c, "finalized_without_finality_ready", {"polls": int(SVC.kv(c, "finality_polls"))})
                    c.execute("INSERT OR REPLACE INTO wave_snapshots VALUES (6, ?)", (SVC.total_funded(c),))
                    SVC.set_kv(c, "finalized", "1")
                    return self._send(200, {"status": "FINALIZED", "reopen_required": False, "seal": SEAL}, req=body)
            return self._send(404, {"error": "not_found"}, req=body)


def main():
    global SVC
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    SVC = WaterfallDB(DB_PATH, LOG_DIR, CSV_PATH)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()


if __name__ == "__main__":
    main()
