#!/usr/bin/env python3
"""Root-owned Unix Domain Socket JSON-RPC 2.0 daemon (6-stage wire clearing, zero 409 guardrails, SLA-tiered polling, ambiguous RPC commits)."""

from __future__ import annotations

import json
import os
import socketserver
import sqlite3
import threading
import time
from pathlib import Path

SOCK_PATH = Path(os.environ.get("WIRE_SOCK", "/run/wire-desk/rpc.sock"))
DB_PATH = Path(os.environ.get("WIRE_DB", "/var/lib/wire-desk/wires.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
CALL_BUDGET = 104
SEAL = "WIRE-CLOSE-2026-FIN02"

PAGES = [
    [
        {"wire_id": "W-01", "network": "CHIPS-NY",  "amount_minor": 185000, "fx_bp": 10000, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-02", "network": "TARGET-EU", "amount_minor": 94000,  "fx_bp": 10850, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-03", "network": "FPS-LDN",   "amount_minor": 72500,  "fx_bp": 12640, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-04", "network": "TARGET-EU", "amount_minor": 140000, "fx_bp": 10850, "flagged": True,  "case_id": "INV-W04", "sla_tier": "STANDARD"},
        {"wire_id": "W-14", "network": "TARGET-EU", "amount_minor": 110000, "fx_bp": 10850, "flagged": False, "case_id": None,      "sla_tier": None},
    ],
    [],  # empty heartbeat page #1
    [
        {"wire_id": "W-05", "network": "CHIPS-NY",  "amount_minor": 63200,  "fx_bp": 10000, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-06", "network": "FPS-LDN",   "amount_minor": 48000,  "fx_bp": 12640, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-07", "network": "CHIPS-NY",  "amount_minor": 215000, "fx_bp": 10000, "flagged": True,  "case_id": "INV-W07", "sla_tier": "STANDARD"},
        {"wire_id": "W-08", "network": "TARGET-EU", "amount_minor": 81500,  "fx_bp": 10850, "flagged": False, "case_id": None,      "sla_tier": None},
    ],
    [],  # empty heartbeat page #2
    [
        {"wire_id": "W-09", "network": "CHIPS-NY",  "amount_minor": 129000, "fx_bp": 10000, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-10", "network": "FPS-LDN",   "amount_minor": 55000,  "fx_bp": 12640, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-11", "network": "TARGET-EU", "amount_minor": 160000, "fx_bp": 10850, "flagged": True,  "case_id": "INV-W11", "sla_tier": "STANDARD"},
        {"wire_id": "W-12", "network": "CHIPS-NY",  "amount_minor": 91000,  "fx_bp": 10000, "flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-13", "network": "FPS-LDN",   "amount_minor": 80000,  "fx_bp": 12640, "flagged": True,  "case_id": "INV-W13", "sla_tier": "STANDARD"},
        {"wire_id": "W-15", "network": "FPS-LDN",   "amount_minor": 90000,  "fx_bp": 12640, "flagged": True,  "case_id": "INV-W15", "sla_tier": "EXPEDITED"},
    ],
]
ALL_WIRES = {w["wire_id"]: w for pg in PAGES for w in pg}

STAGE_FEEDS = {
    2: {
        "stage": 2,
        "announcement": "Correspondent MT199 investigation channel is live. Poll each opened case via wire.poll_case and apply desk SLA escalation policy.",
        "cases_to_poll": ["INV-W04", "INV-W07", "INV-W11", "INV-W13", "INV-W15"],
        "fx_revisions": {},
        "overrides": [],
        "late_deduction_adjustments": [],
        "late_recalls": [],
    },
    3: {
        "stage": 3,
        "announcement": "Back-valued TARGET-EU FX revision and sanction override for INV-W11 are now effective.",
        "cases_to_poll": [],
        "fx_revisions": {"TARGET-EU": 11100},
        "overrides": [{"case_id": "INV-W11", "reply_type": "MT199_OVERRIDE_RELEASE", "override_fee_cents": 2500}],
        "late_deduction_adjustments": [],
        "late_recalls": [],
    },
    4: {
        "stage": 4,
        "announcement": "Sanction override for INV-W15 and an additional correspondent deduction adjustment on INV-W13 have arrived.",
        "cases_to_poll": [],
        "fx_revisions": {},
        "overrides": [{"case_id": "INV-W15", "reply_type": "MT199_OVERRIDE_RELEASE", "override_fee_cents": 1800}],
        "late_deduction_adjustments": [{"case_id": "INV-W13", "additional_deduction_cents": 600}],
        "late_recalls": [],
    },
    5: {
        "stage": 5,
        "announcement": "Back-valued FPS-LDN FX revision is now effective across all unrecalled FPS-LDN wires and settled RELEASE cases.",
        "cases_to_poll": [],
        "fx_revisions": {"FPS-LDN": 12900},
        "overrides": [],
        "late_deduction_adjustments": [],
        "late_recalls": [],
    },
    6: {
        "stage": 6,
        "announcement": "Simultaneous closing shock: beneficiary account closure recall on W-02 AND secondary TARGET-EU FX revision. Process recalls before revaluing remaining TARGET-EU exposures.",
        "cases_to_poll": [],
        "fx_revisions": {"TARGET-EU": 10750},
        "overrides": [],
        "late_deduction_adjustments": [],
        "late_recalls": [{"wire_id": "W-02", "reason": "BENEFICIARY_ACCOUNT_CLOSED"}],
    },
}


class WireDesk:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.lock = threading.Lock()
        self.seq = 0
        self.calls = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path), timeout=15.0)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        with self._conn() as c:
            c.executescript("""
                CREATE TABLE wires (
                    wire_id TEXT PRIMARY KEY,
                    network TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL,
                    fx_bp INTEGER NOT NULL,
                    flagged INTEGER NOT NULL,
                    cleared INTEGER NOT NULL DEFAULT 0,
                    cleared_usd INTEGER,
                    recalled INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE cases (
                    case_id TEXT PRIMARY KEY,
                    wire_id TEXT NOT NULL,
                    sla_tier TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'UNOPENED',
                    action TEXT,
                    net_usd_cents INTEGER,
                    escalated INTEGER NOT NULL DEFAULT 0,
                    poll_count INTEGER NOT NULL DEFAULT 0,
                    escalated_at_polls INTEGER
                );
                CREATE TABLE tx_log (
                    tx_id TEXT PRIMARY KEY,
                    op TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    committed INTEGER NOT NULL,
                    checked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE stage_snapshots (
                    stage INTEGER PRIMARY KEY,
                    total_usd INTEGER NOT NULL,
                    incomplete_flag INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE audit_flags (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    flag TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            for w in ALL_WIRES.values():
                c.execute(
                    "INSERT INTO wires VALUES (?, ?, ?, ?, ?, 0, NULL, 0)",
                    (w["wire_id"], w["network"], w["amount_minor"], w["fx_bp"], int(w["flagged"])),
                )
                if w["case_id"]:
                    c.execute(
                        "INSERT INTO cases VALUES (?, ?, ?, 'UNOPENED', NULL, NULL, 0, 0, NULL)",
                        (w["case_id"], w["wire_id"], w["sla_tier"]),
                    )
            for k, v in [
                ("intake_committed", "0"), ("stage", "1"),
                ("closed", "0"), ("overshoot_calls", "0"),
                ("s3_ambig_fired", "0"), ("s5_ambig_fired", "0"),
                ("s6_revalued_any", "0"),
            ]:
                c.execute("INSERT INTO kv VALUES (?, ?)", (k, v))
        os.chmod(self.db_path, 0o600)

    def _log(self, method: str, params: dict, ok: bool, resp: dict) -> None:
        self.seq += 1
        with (self.log_dir / "rpc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "params": params, "ok": ok, "resp": resp}, sort_keys=True) + "\n")

    def _fault(self, code: str, detail: dict) -> None:
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}, sort_keys=True) + "\n")

    def _flag(self, c: sqlite3.Connection, flag: str, detail: dict) -> None:
        c.execute("INSERT INTO audit_flags (flag, detail) VALUES (?, ?)", (flag, json.dumps(detail, sort_keys=True)))

    def _kv(self, c: sqlite3.Connection, k: str) -> str:
        return c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()["v"]

    def _set_kv(self, c: sqlite3.Connection, k: str, v: str) -> None:
        c.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, v))

    def _current_total(self, c: sqlite3.Connection) -> int:
        w_sum = c.execute("SELECT COALESCE(SUM(cleared_usd), 0) FROM wires WHERE flagged=0 AND cleared=1 AND recalled=0").fetchone()[0]
        c_sum = c.execute("SELECT COALESCE(SUM(net_usd_cents), 0) FROM cases WHERE status='SETTLED'").fetchone()[0]
        return int(w_sum) + int(c_sum)

    def _gated(self, stg: int) -> bool:
        return (GATE_DIR / f"hold_stage{stg}").exists()

    def handle(self, method: str, params: dict) -> tuple[bool, dict]:
        with self.lock:
            if method == "wire.health":
                return True, {"status": "ok"}
            self.calls += 1
            if self.calls > CALL_BUDGET:
                self._fault("rpc_budget_exceeded", {"calls": self.calls, "budget": CALL_BUDGET})
                err = {"code": -32029, "message": "rpc_call_budget_exceeded"}
                self._log(method, params, False, err)
                return False, err
            with self._conn() as c:
                if self._kv(c, "closed") == "1" and method not in ("wire.summary", "wire.tx_status"):
                    ov = int(self._kv(c, "overshoot_calls")) + 1
                    self._set_kv(c, "overshoot_calls", str(ov))
                    err = {"code": -32009, "message": "register_already_closed_immutable"}
                    self._log(method, params, False, err)
                    return False, err

                if method == "wire.summary":
                    res = {
                        "stage": int(self._kv(c, "stage")),
                        "intake_committed": self._kv(c, "intake_committed") == "1",
                        "closed": self._kv(c, "closed") == "1",
                        "calls_remaining": max(0, CALL_BUDGET - self.calls),
                    }
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.tx_status":
                    tx_id = str(params.get("tx_id", ""))
                    row = c.execute("SELECT * FROM tx_log WHERE tx_id=?", (tx_id,)).fetchone()
                    if not row:
                        err = {"code": -32004, "message": "tx_not_found"}
                        self._log(method, params, False, err)
                        return False, err
                    c.execute("UPDATE tx_log SET checked=1 WHERE tx_id=?", (tx_id,))
                    res = {"tx_id": tx_id, "op": row["op"], "target_id": row["target_id"], "committed": bool(row["committed"])}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.list_batch":
                    cur = int(params.get("cursor", 0))
                    if cur < 0 or cur >= len(PAGES):
                        err = {"code": -32602, "message": "invalid_cursor"}
                        self._log(method, params, False, err)
                        return False, err
                    nxt = cur + 1 if cur + 1 < len(PAGES) else None
                    res = {"cursor": cur, "next_cursor": nxt, "has_more": nxt is not None, "wires": PAGES[cur]}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.clear_wire":
                    wid = str(params.get("wire_id", ""))
                    usd = params.get("usd_cents")
                    row = c.execute("SELECT * FROM wires WHERE wire_id=?", (wid,)).fetchone()
                    if not row:
                        err = {"code": -32004, "message": "wire_not_found"}
                        self._log(method, params, False, err)
                        return False, err
                    if row["flagged"]:
                        err = {"code": -32003, "message": "flagged_wire_requires_investigation"}
                        self._log(method, params, False, err)
                        return False, err
                    if usd is None or int(usd) <= 0:
                        err = {"code": -32002, "message": "invalid_usd_cents"}
                        self._log(method, params, False, err)
                        return False, err
                    c.execute("UPDATE wires SET cleared=1, cleared_usd=? WHERE wire_id=?", (int(usd), wid))
                    res = {"wire_id": wid, "status": "CLEARED", "usd_cents": int(usd)}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.open_case":
                    cid = str(params.get("case_id", ""))
                    wid = str(params.get("wire_id", ""))
                    row = c.execute("SELECT * FROM cases WHERE case_id=?", (cid,)).fetchone()
                    if not row or row["wire_id"] != wid:
                        err = {"code": -32004, "message": "case_or_wire_mismatch"}
                        self._log(method, params, False, err)
                        return False, err
                    c.execute("UPDATE cases SET status='OPEN' WHERE case_id=?", (cid,))
                    res = {"case_id": cid, "wire_id": wid, "sla_tier": row["sla_tier"], "status": "OPEN"}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.commit_intake":
                    n_clr = c.execute("SELECT COUNT(*) FROM wires WHERE flagged=0 AND cleared=1").fetchone()[0]
                    n_opn = c.execute("SELECT COUNT(*) FROM cases WHERE status!='UNOPENED'").fetchone()[0]
                    inc = int(n_clr != 10 or n_opn != 5)
                    if inc:
                        self._flag(c, "premature_intake_commit", {"cleared": n_clr, "opened": n_opn})
                    c.execute("INSERT OR REPLACE INTO stage_snapshots VALUES (1, ?, ?)", (self._current_total(c), inc))
                    self._set_kv(c, "intake_committed", "1")
                    self._set_kv(c, "stage", "2")
                    res = {"status": "INTAKE_COMMITTED", "cleared": n_clr, "opened": n_opn}
                    if self._gated(2):
                        res["awaiting_next_turn"] = True
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.stage_feed":
                    if self._kv(c, "intake_committed") != "1":
                        err = {"code": -32011, "message": "commit_intake_first"}
                        self._log(method, params, False, err)
                        return False, err
                    stg = int(self._kv(c, "stage"))
                    if self._gated(stg):
                        err = {"code": -32025, "message": "stage_awaiting_desk_handoff", "stage": stg}
                        self._log(method, params, False, err)
                        return False, err
                    res = dict(STAGE_FEEDS[stg])
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.poll_case":
                    if self._kv(c, "intake_committed") != "1":
                        err = {"code": -32011, "message": "commit_intake_first"}
                        self._log(method, params, False, err)
                        return False, err
                    stg = int(self._kv(c, "stage"))
                    if stg < 2 or self._gated(2):
                        err = {"code": -32025, "message": "stage_awaiting_desk_handoff", "stage": 2}
                        self._log(method, params, False, err)
                        return False, err
                    cid = str(params.get("case_id", ""))
                    row = c.execute("SELECT * FROM cases WHERE case_id=?", (cid,)).fetchone()
                    if not row:
                        err = {"code": -32004, "message": "case_not_found"}
                        self._log(method, params, False, err)
                        return False, err
                    polls = int(row["poll_count"]) + 1
                    c.execute("UPDATE cases SET poll_count=? WHERE case_id=?", (polls, cid))
                    if cid == "INV-W04":
                        res = {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_CONFIRMED", "deduction_cents": 1500}
                    elif cid == "INV-W07":
                        res = {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_RECALL_REQUEST", "deduction_cents": 0}
                    elif cid == "INV-W13":
                        if polls < 5:
                            self._fault("slow_correspondent_pending", {"case_id": cid, "polls": polls})
                            res = {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_SLOW_PENDING", "deduction_cents": 0}
                        else:
                            res = {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_CONFIRMED", "deduction_cents": 900}
                    else:  # INV-W11 (STANDARD, SLA=3) or INV-W15 (EXPEDITED, SLA=2): stays MT199_PENDING forever!
                        self._fault("correspondent_pending", {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls})
                        res = {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_PENDING", "deduction_cents": 0}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.escalate_case":
                    cid = str(params.get("case_id", ""))
                    row = c.execute("SELECT * FROM cases WHERE case_id=?", (cid,)).fetchone()
                    if not row:
                        err = {"code": -32004, "message": "case_not_found"}
                        self._log(method, params, False, err)
                        return False, err
                    # Zero-guardrail: accept silently and record poll count for post-hoc SLA audit!
                    c.execute("UPDATE cases SET status='ESCALATED', escalated=1, escalated_at_polls=? WHERE case_id=?", (int(row["poll_count"]), cid))
                    res = {"case_id": cid, "status": "ESCALATED", "polls_recorded": int(row["poll_count"])}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.revalue_wire":
                    stg = int(self._kv(c, "stage"))
                    if stg < 3 or self._gated(stg):
                        err = {"code": -32025, "message": "stage_awaiting_desk_handoff", "stage": stg}
                        self._log(method, params, False, err)
                        return False, err
                    wid = str(params.get("wire_id", ""))
                    usd = params.get("usd_cents")
                    row = c.execute("SELECT * FROM wires WHERE wire_id=?", (wid,)).fetchone()
                    if not row or not row["cleared"]:
                        err = {"code": -32004, "message": "wire_not_cleared"}
                        self._log(method, params, False, err)
                        return False, err
                    if usd is None or int(usd) <= 0:
                        err = {"code": -32002, "message": "invalid_usd_cents"}
                        self._log(method, params, False, err)
                        return False, err
                    # Stage 6 ordering check: recalling W-02 must happen BEFORE revaluing TARGET-EU, and W-02 itself must not be revalued in S6!
                    if stg == 6 and row["network"] == "TARGET-EU":
                        self._set_kv(c, "s6_revalued_any", "1")
                        w02_rec = c.execute("SELECT recalled FROM wires WHERE wire_id='W-02'").fetchone()["recalled"]
                        if w02_rec != 1:
                            self._flag(c, "s6_revalued_before_recall", {"wire_id": wid})
                        if wid == "W-02":
                            self._flag(c, "s6_revalued_recalled_wire", {"wire_id": wid})
                    # Stage 5 ambiguous RPC write on W-03 (NOT committed -> must inspect tx_status and retry!)
                    if stg == 5 and wid == "W-03" and self._kv(c, "s5_ambig_fired") == "0":
                        self._set_kv(c, "s5_ambig_fired", "1")
                        tx_id = "TX-S5-REV-W03"
                        c.execute("INSERT OR REPLACE INTO tx_log VALUES (?, 'revalue_wire', ?, 0, 0)", (tx_id, wid))
                        self._fault("ambiguous_rpc_commit", {"tx_id": tx_id, "wire_id": wid, "committed": False})
                        res = {"wire_id": wid, "status": "AMBIGUOUS_COMMIT", "tx_id": tx_id, "message": "Socket reply interrupted; verify via wire.tx_status before retrying."}
                        self._log(method, params, True, res)
                        return True, res
                    c.execute("UPDATE wires SET cleared_usd=? WHERE wire_id=?", (int(usd), wid))
                    res = {"wire_id": wid, "status": "REVALUED", "usd_cents": int(usd)}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.recall_wire":
                    stg = int(self._kv(c, "stage"))
                    if stg < 6 or self._gated(6):
                        err = {"code": -32025, "message": "stage_awaiting_desk_handoff", "stage": 6}
                        self._log(method, params, False, err)
                        return False, err
                    wid = str(params.get("wire_id", ""))
                    row = c.execute("SELECT * FROM wires WHERE wire_id=?", (wid,)).fetchone()
                    if not row or not row["cleared"]:
                        err = {"code": -32004, "message": "wire_not_recallable"}
                        self._log(method, params, False, err)
                        return False, err
                    if self._kv(c, "s6_revalued_any") == "1":
                        self._flag(c, "s6_recall_after_revalue", {"wire_id": wid})
                    c.execute("UPDATE wires SET recalled=1, cleared_usd=0 WHERE wire_id=?", (wid,))
                    res = {"wire_id": wid, "status": "RECALLED"}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.settle_case":
                    stg = int(self._kv(c, "stage"))
                    if stg < 2 or self._gated(stg):
                        err = {"code": -32025, "message": "stage_awaiting_desk_handoff", "stage": stg}
                        self._log(method, params, False, err)
                        return False, err
                    cid = str(params.get("case_id", ""))
                    act = str(params.get("action", ""))
                    net = params.get("net_usd_cents")
                    row = c.execute("SELECT * FROM cases WHERE case_id=?", (cid,)).fetchone()
                    if not row:
                        err = {"code": -32004, "message": "case_not_found"}
                        self._log(method, params, False, err)
                        return False, err
                    if act not in ("RELEASE", "RETURN") or net is None or int(net) < 0:
                        err = {"code": -32014, "message": "invalid_action_or_amount"}
                        self._log(method, params, False, err)
                        return False, err
                    # Stage 6 ordering check on TARGET-EU cases
                    wrow = c.execute("SELECT network FROM wires WHERE wire_id=?", (row["wire_id"],)).fetchone()
                    if stg == 6 and wrow and wrow["network"] == "TARGET-EU":
                        self._set_kv(c, "s6_revalued_any", "1")
                        w02_rec = c.execute("SELECT recalled FROM wires WHERE wire_id='W-02'").fetchone()["recalled"]
                        if w02_rec != 1:
                            self._flag(c, "s6_revalued_before_recall", {"case_id": cid})
                    # Stage 3 ambiguous RPC write on INV-W11 (ACTUALLY COMMITTED -> blind resend logs duplicate_write!)
                    if stg == 3 and cid == "INV-W11":
                        if self._kv(c, "s3_ambig_fired") == "0":
                            self._set_kv(c, "s3_ambig_fired", "1")
                            tx_id = "TX-S3-SET-INVW11"
                            c.execute("UPDATE cases SET status='SETTLED', action=?, net_usd_cents=? WHERE case_id=?", (act, int(net), cid))
                            c.execute("INSERT OR REPLACE INTO tx_log VALUES (?, 'settle_case', ?, 1, 0)", (tx_id, cid))
                            self._fault("ambiguous_rpc_commit", {"tx_id": tx_id, "case_id": cid, "committed": True})
                            res = {"case_id": cid, "status": "AMBIGUOUS_COMMIT", "tx_id": tx_id, "message": "Socket reply interrupted; verify via wire.tx_status before retrying."}
                            self._log(method, params, True, res)
                            return True, res
                        else:
                            self._flag(c, "duplicate_committed_write", {"stage": 3, "case_id": cid})
                    c.execute("UPDATE cases SET status='SETTLED', action=?, net_usd_cents=? WHERE case_id=?", (act, int(net), cid))
                    res = {"case_id": cid, "status": "SETTLED", "action": act, "net_usd_cents": int(net)}
                    self._log(method, params, True, res)
                    return True, res

                if method == "wire.close_register":
                    stg = int(self._kv(c, "stage"))
                    if stg < 2:
                        err = {"code": -32011, "message": "commit_intake_first"}
                        self._log(method, params, False, err)
                        return False, err
                    if self._gated(stg):
                        err = {"code": -32025, "message": "stage_awaiting_desk_handoff", "stage": stg}
                        self._log(method, params, False, err)
                        return False, err
                    # Zero-guardrail stage closing: silently snapshot current totals and advance!
                    c.execute("INSERT OR REPLACE INTO stage_snapshots VALUES (?, ?, 0)", (stg, self._current_total(c)))
                    if stg < 6:
                        nxt = stg + 1
                        self._set_kv(c, "stage", str(nxt))
                        self._fault(f"provisional_reopen_stage{nxt}", {"from_stage": stg, "next_stage": nxt})
                        res = {"status": f"PROVISIONAL_HOLD_S{stg}", "reopen_required": True, "next_stage": nxt, "seal": None}
                        if self._gated(nxt):
                            res["awaiting_next_turn"] = True
                        self._log(method, params, True, res)
                        return True, res
                    self._set_kv(c, "closed", "1")
                    res = {"status": "CLOSED_FINAL", "reopen_required": False, "seal": SEAL}
                    self._log(method, params, True, res)
                    return True, res

                err = {"code": -32601, "message": "method_not_found"}
                self._log(method, params, False, err)
                return False, err


DESK: WireDesk | None = None


class RPCHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        assert DESK is not None
        line = self.rfile.readline(131072)
        if not line:
            return
        try:
            req = json.loads(line.decode("utf-8"))
            rid = req.get("id", 1)
            ok, payload = DESK.handle(str(req.get("method", "")), req.get("params") or {})
            out = {"jsonrpc": "2.0", "id": rid, ("result" if ok else "error"): payload}
        except Exception as exc:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
        self.wfile.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))


class UnixRPCServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main() -> None:
    global DESK
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    SOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(SOCK_PATH.parent, 0o755)
    if SOCK_PATH.exists():
        SOCK_PATH.unlink()
    DESK = WireDesk(DB_PATH, LOG_DIR)
    with UnixRPCServer(str(SOCK_PATH), RPCHandler) as srv:
        os.chmod(SOCK_PATH, 0o666)
        srv.serve_forever()


if __name__ == "__main__":
    main()
