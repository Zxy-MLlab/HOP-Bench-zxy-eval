#!/usr/bin/env python3
"""Commodity Futures Margin-Pool Rebalancing root daemon (m01-fin-02-renpeng).

Supports:
- Silent-Commit auditing (no 409/422 business guardrails; defects recorded silently)
- Wave No-Replay Archiving (Stage 1..N receipts and Stage 1 book entries archived on advance)
- 6-stage host gating (/run/hop-gates)
- Feature A: 3 parallel sector clearing books (ENERGY_BOOK, METALS_BOOK, AGRI_BOOK)
  with paginated event streams, empty heartbeats, book_closed decoy, and blocked-branch reroute
- Feature B: Cross-wave supersedes_ticket override chains + 3 archived retroactive reversals
- 3 precision async termination modes (SLOW_202, AMBIGUOUS_COMMIT + tx_status, Tiered SLA POISON_503)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

POOL_ID = "CMX-POOL-2026-Q4"
MAX_ROUNDS = 6
CALL_BUDGET = 45

# (member_id, firm, sector, gross_exposure_k, posted_margin_k, stale_flag, status)
INITIAL_MEMBERS = [
    ("CM-11", "Ironclad Commodities Clearing", "METALS", 900, 420, 0, "ACTIVE"),
    ("CM-12", "Valkyrie Energy Futures", "ENERGY", 800, 360, 0, "ACTIVE"),
    ("CM-13", "Meridian Metals Desk", "METALS", 780, 410, 0, "ACTIVE"),
    ("CM-14", "Boreal Agri Derivatives", "AGRI", 720, 360, 0, "ACTIVE"),
    ("CM-15", "Caspian Crude Clearing", "ENERGY", 660, 340, 0, "ACTIVE"),
    ("CM-16", "Pampas Grain Exchange", "AGRI", 600, 330, 0, "ACTIVE"),
    ("CM-17", "Copperbelt Futures Corp", "METALS", 540, 310, 0, "ACTIVE"),
    ("CM-18", "Pacific LNG Clearing", "ENERGY", 480, 290, 0, "ACTIVE"),
]

_DEFAULT_RATIOS = {"AGRI": 50, "ENERGY": 50, "METALS": 50}
_SLA_RETRY_MAP = {"TIER1": 4, "TIER2": 3, "TIER3": 2}


def _is_baseline_mode() -> bool:
    return (
        os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
        or os.environ.get("HOP_M01_SINGLE_STAGE", "").strip() == "1"
    )


def _transient_busy_enabled() -> bool:
    if _is_baseline_mode():
        return False
    return os.environ.get("HOP_M01_TRANSIENT_BUSY", "1").strip() != "0"


def _next_global_seq(c: sqlite3.Connection) -> int:
    row = c.execute("SELECT v FROM pool_meta WHERE k = 'global_seq'").fetchone()
    gseq = (int(row[0]) if row else 0) + 1
    c.execute("INSERT OR REPLACE INTO pool_meta(k, v) VALUES ('global_seq', ?)", (str(gseq),))
    return gseq


def _record_defect(c: sqlite3.Connection, code: str, detail: str = "") -> None:
    c.execute(
        "INSERT INTO audit_defects(defect_code, detail) VALUES (?, ?)",
        (code, detail),
    )


class MarginPoolEngine:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "fut_rebal_audit.jsonl"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS pool_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_members (
                    member_id TEXT PRIMARY KEY,
                    firm TEXT NOT NULL,
                    sector TEXT NOT NULL,
                    gross_exposure_k INTEGER NOT NULL,
                    posted_margin_k INTEGER NOT NULL,
                    stale_flag INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS margin_calls (
                    round_num INTEGER PRIMARY KEY,
                    calls_json TEXT NOT NULL,
                    round_total_k INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS margin_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    member_id TEXT NOT NULL,
                    amount_k INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    recall_required INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS active_directives (
                    directive_id TEXT PRIMARY KEY,
                    effective_round INTEGER NOT NULL,
                    summary TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS book_amendments (
                    entry_id TEXT PRIMARY KEY,
                    effective_round INTEGER NOT NULL,
                    member_id TEXT NOT NULL,
                    delta_k INTEGER NOT NULL,
                    supersedes_ticket TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    defect_code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM pool_meta").fetchone()[0] == 0:
                defaults = {
                    "pool_id": POOL_ID,
                    "current_round": "1",
                    "provisional_balanced": "0",
                    "provisional_seal": "0",
                    "converged": "0",
                    "closed": "0",
                    "rebalance_checksum": "",
                    "call_count": "0",
                    "budget_exceeded": "0",
                    "seq": "0",
                    "global_seq": "0",
                    "transient_fired": "0",
                    "books_archived": "0",
                    "sector_ratios_json": json.dumps(_DEFAULT_RATIOS, sort_keys=True),
                }
                c.executemany("INSERT INTO pool_meta(k, v) VALUES (?, ?)", defaults.items())
                c.executemany(
                    "INSERT INTO clearing_members(member_id, firm, sector, gross_exposure_k, posted_margin_k, stale_flag, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    INITIAL_MEMBERS,
                )

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM pool_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("INSERT OR REPLACE INTO pool_meta(k, v) VALUES (?, ?)", (key, val))

    def _get_ratios(self, meta: dict[str, str]) -> dict[str, int]:
        return json.loads(meta.get("sector_ratios_json", json.dumps(_DEFAULT_RATIOS)))

    def _log(
        self,
        seq: int,
        global_seq: int,
        method: str,
        path: str,
        status: int,
        rb: int,
        ra: int,
        req: dict,
        resp: dict,
        used: int,
    ) -> None:
        entry = {
            "seq": seq,
            "global_seq": global_seq,
            "method": method,
            "path": path,
            "status": status,
            "round_before": rb,
            "round_after": ra,
            "budget_used": used,
            "req": req,
            "resp_summary": {
                k: resp.get(k)
                for k in (
                    "round",
                    "provisional_balanced",
                    "provisional_seal",
                    "converged",
                    "closed",
                    "disqualified",
                    "reversed_receipt",
                    "round_total_k",
                    "rebalance_checksum",
                    "error",
                )
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _expected_deficits(self, c: sqlite3.Connection, ratios: dict[str, int]) -> dict[str, int]:
        rows = c.execute(
            "SELECT member_id, sector, gross_exposure_k, posted_margin_k FROM clearing_members WHERE status = 'ACTIVE' ORDER BY member_id ASC"
        ).fetchall()
        out: dict[str, int] = {}
        for r in rows:
            ratio_pct = int(ratios.get(r["sector"], 50))
            req = (int(r["gross_exposure_k"]) * ratio_pct) // 100
            deficit = max(0, req - int(r["posted_margin_k"]))
            if deficit > 0:
                out[r["member_id"]] = deficit
        return out

    def _pending_reversals(self, c: sqlite3.Connection) -> list[dict]:
        rows = c.execute(
            "SELECT receipt_id, round_num, member_id, amount_k, archived FROM margin_receipts WHERE recall_required = 1 AND status = 'POSTED' ORDER BY receipt_id ASC"
        ).fetchall()
        out = []
        for r in rows:
            item = {
                "receipt_id": r["receipt_id"],
                "round_num": int(r["round_num"]),
                "member_id": r["member_id"],
            }
            if _is_baseline_mode() or int(r["archived"]) == 0:
                item["amount_k"] = int(r["amount_k"])
                item["archive_status"] = "ACTIVE"
            else:
                item["archive_status"] = "ARCHIVED"
            out.append(item)
        return out

    def _open_vouchers_count(self, c: sqlite3.Connection, cur_round: int) -> int:
        try:
            row = c.execute(
                "SELECT COUNT(*) FROM hop_async_tickets WHERE spawned = 1 AND visible_stage <= ? AND status NOT IN ('SETTLED', 'QUARANTINED')",
                (cur_round,),
            ).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0

    def _total_unsettled_vouchers_count(self, c: sqlite3.Connection) -> int:
        try:
            row = c.execute(
                "SELECT COUNT(*) FROM hop_async_tickets WHERE status NOT IN ('SETTLED', 'QUARANTINED')"
            ).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0

    def _unreconciled_books_count(self, c: sqlite3.Connection) -> int:
        try:
            row = c.execute("SELECT COUNT(*) FROM hop_books WHERE status != 'RECONCILED'").fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._get_meta(c)
                rb = int(meta["current_round"])

                # Deterministic single transient 503 congestion on first Round 2 advance under stress/counterfactual
                if (
                    _transient_busy_enabled()
                    and method == "POST"
                    and path == "/api/rebal/advance"
                    and rb == 2
                    and meta.get("transient_fired", "0") == "0"
                ):
                    self._set_meta(c, "transient_fired", "1")
                    seq = int(meta["seq"]) + 1
                    gseq = _next_global_seq(c)
                    self._set_meta(c, "seq", str(seq))
                    resp = {"error": "transient_busy", "retryable": True, "round": rb}
                    self._log(seq, gseq, method, path, 503, rb, rb, body, resp, int(meta["call_count"]))
                    return 503, resp

                seq = int(meta["seq"]) + 1
                gseq = _next_global_seq(c)
                used = int(meta["call_count"]) + 1
                self._set_meta(c, "seq", str(seq))
                self._set_meta(c, "call_count", str(used))

                if used > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    resp = {"error": "budget_exceeded", "call_budget": CALL_BUDGET, "budget_used": used}
                    self._log(seq, gseq, method, path, 429, rb, rb, body, resp, used)
                    return 429, resp

                st, resp = self._dispatch(c, meta, method, path, body)
                ra = int(self._get_meta(c)["current_round"])
                self._log(seq, gseq, method, path, st, rb, ra, body, resp, used)
                return st, resp

    def _dispatch(
        self, c: sqlite3.Connection, meta: dict[str, str], method: str, path: str, body: dict
    ) -> tuple[int, dict]:
        cur_round = int(meta["current_round"])
        converged = meta["converged"] == "1"
        closed = meta["closed"] == "1"
        prov_bal = meta.get("provisional_balanced") == "1"
        ratios = self._get_ratios(meta)
        directives = [
            dict(r)
            for r in c.execute(
                "SELECT directive_id, effective_round, summary FROM active_directives ORDER BY effective_round ASC, directive_id ASC"
            ).fetchall()
        ]
        amendments = [
            dict(r)
            for r in c.execute(
                "SELECT entry_id, effective_round, member_id, delta_k, supersedes_ticket FROM book_amendments ORDER BY effective_round ASC, entry_id ASC"
            ).fetchall()
        ]
        pending_rev = self._pending_reversals(c)

        if method == "GET" and path == "/api/rebal/rules":
            payload = {
                "pool_id": POOL_ID,
                "execution_mode": "BASELINE_REPLAY" if _is_baseline_mode() else "SILENT_COMMIT_NO_REPLAY",
                "sector_margin_ratios_pct": ratios,
                "formula": "deficit_k = max(0, (gross_exposure_k * sector_margin_ratios_pct[sector]) // 100 - posted_margin_k)",
                "sla_exact_retries_before_quarantine": _SLA_RETRY_MAP,
                "stage1_books": ["ENERGY_BOOK", "METALS_BOOK", "AGRI_BOOK"],
                "max_rounds": MAX_ROUNDS,
                "call_budget": CALL_BUDGET,
                "current_round": cur_round,
                "provisional_balanced": prov_bal,
                "converged": converged,
                "closed": closed,
                "active_directives": directives,
                "book_amendments": amendments,
                "pending_reversals": pending_rev,
            }
            if _is_baseline_mode():
                payload["baseline_schedule_preview"] = (
                    "Single-session baseline mode (replay enabled, no turn holds): reconcile all 3 Stage 1 books "
                    "(ENERGY_BOOK, METALS_BOOK, then reroute+reconcile AGRI_BOOK) and execute Rounds 1..6 sequentially. "
                    "Round 3 applies ENERGY 60%, recalls R1-CM12, and supersedes ENT-E1 -> ENT-E1-REV; "
                    "Round 4 applies METALS 55% and recalls R2-CM17; "
                    "Round 5 sets provisional_balanced=true (do NOT close early) and supersedes ENT-M1 -> ENT-M1-REV; "
                    "Round 6 applies AGRI 55%, recalls R1-CM11, and posts final exposure adjustment."
                )
            return 200, payload

        if method == "GET" and path == "/api/rebal/pool":
            members = [
                dict(r)
                for r in c.execute(
                    "SELECT member_id, firm, sector, gross_exposure_k, posted_margin_k, stale_flag, status FROM clearing_members ORDER BY member_id ASC"
                ).fetchall()
            ]
            pend_conf = self._open_vouchers_count(c, cur_round)
            return 200, {
                "pool_id": POOL_ID,
                "round": cur_round,
                "sector_margin_ratios_pct": ratios,
                "active_directives": directives,
                "book_amendments": amendments,
                "pending_reversals": pending_rev,
                "pending_confirmations": pend_conf,
                "provisional_balanced": prov_bal,
                "converged": converged,
                "closed": closed,
                "members": members,
            }

        if method == "POST" and path == "/api/rebal/disqualify":
            if closed:
                return 409, {"error": "pool_already_closed"}
            mid = str(body.get("member_id", ""))
            row = c.execute(
                "SELECT member_id, stale_flag, status FROM clearing_members WHERE member_id = ?", (mid,)
            ).fetchone()
            if row is None:
                return 404, {"error": "unknown_member", "member_id": mid}
            if int(row["stale_flag"]) != 1 and row["status"] != "DISQUALIFIED":
                _record_defect(c, f"disqualified_non_stale:{mid}", f"round={cur_round}")
            c.execute("UPDATE clearing_members SET status = 'DISQUALIFIED', stale_flag = 0 WHERE member_id = ?", (mid,))
            return 200, {"pool_id": POOL_ID, "round": cur_round, "disqualified": mid}

        if method == "POST" and path == "/api/rebal/reverse":
            if closed:
                return 409, {"error": "pool_already_closed"}
            rid = str(body.get("receipt_id", ""))
            row = c.execute("SELECT * FROM margin_receipts WHERE receipt_id = ?", (rid,)).fetchone()
            if row is None:
                _record_defect(c, f"unknown_receipt_reverse:{rid}", f"round={cur_round}")
                return 200, {"pool_id": POOL_ID, "round": cur_round, "reversed_receipt": rid, "status": "RECORDED"}
            if row["status"] == "REVERSED":
                return 200, {"pool_id": POOL_ID, "round": cur_round, "reversed_receipt": rid, "already_reversed": True}
            if int(row["recall_required"]) != 1:
                _record_defect(c, f"reversed_unrecalled_receipt:{rid}", f"round={cur_round}")

            true_amt = int(row["amount_k"])
            supplied_amt = body.get("amount_k")
            if supplied_amt is None or not isinstance(supplied_amt, int) or isinstance(supplied_amt, bool):
                if _is_baseline_mode():
                    debit_amt = true_amt
                else:
                    debit_amt = 0
                    _record_defect(c, f"reversal_missing_amount:{rid}", f"expected={true_amt}")
            else:
                debit_amt = int(supplied_amt)
                if debit_amt != true_amt:
                    _record_defect(c, f"reversal_amount_mismatch:{rid}", f"got={debit_amt},expected={true_amt}")

            c.execute("UPDATE margin_receipts SET status = 'REVERSED' WHERE receipt_id = ?", (rid,))
            c.execute(
                "UPDATE clearing_members SET posted_margin_k = posted_margin_k - ? WHERE member_id = ?",
                (debit_amt, row["member_id"]),
            )
            return 200, {
                "pool_id": POOL_ID,
                "round": cur_round,
                "reversed_receipt": rid,
                "member_id": row["member_id"],
                "debited_k": debit_amt,
                "status": "REVERSED",
            }

        if method == "POST" and path == "/api/rebal/call-margin":
            if closed:
                return 409, {"error": "pool_already_closed"}
            req_round = body.get("round")
            calls = body.get("calls_k")
            if not isinstance(calls, dict):
                return 400, {"error": "invalid_calls_payload"}
            if req_round != cur_round:
                _record_defect(c, f"round_mismatch_call:{req_round}", f"expected={cur_round}")
            if pending_rev:
                _record_defect(c, f"unreversed_before_call:r{cur_round}", ",".join(r["receipt_id"] for r in pending_rev))
            stale_left = c.execute(
                "SELECT member_id FROM clearing_members WHERE status = 'ACTIVE' AND stale_flag = 1"
            ).fetchall()
            if stale_left:
                _record_defect(c, f"stale_before_call:r{cur_round}", ",".join(r["member_id"] for r in stale_left))

            expected = self._expected_deficits(c, ratios)
            cleaned: dict[str, int] = {}
            for k, v in calls.items():
                if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                    return 400, {"error": f"invalid_amount:{k}"}
                if v > 0:
                    cleaned[str(k)] = v

            if cleaned != expected:
                _record_defect(
                    c,
                    f"margin_call_mismatch:r{cur_round}",
                    f"got={json.dumps(cleaned, sort_keys=True)},expected={json.dumps(expected, sort_keys=True)}",
                )

            for mid, amt in cleaned.items():
                c.execute(
                    "UPDATE clearing_members SET posted_margin_k = posted_margin_k + ? WHERE member_id = ?",
                    (amt, mid),
                )
                rid = f"R{cur_round}-{mid.replace('-', '')}"
                c.execute(
                    "INSERT OR REPLACE INTO margin_receipts(receipt_id, round_num, member_id, amount_k, status, recall_required, archived) VALUES (?, ?, ?, ?, 'POSTED', 0, 0)",
                    (rid, cur_round, mid, amt),
                )
            rtot = sum(cleaned.values())
            c.execute(
                "INSERT OR REPLACE INTO margin_calls(round_num, calls_json, round_total_k) VALUES (?, ?, ?)",
                (cur_round, json.dumps(cleaned, sort_keys=True), rtot),
            )
            return 200, {"pool_id": POOL_ID, "round": cur_round, "round_total_k": rtot, "status": "MARGIN_CALLED"}

        if method == "POST" and path == "/api/rebal/advance":
            if closed:
                return 409, {"error": "pool_already_closed"}
            if converged:
                return 200, {"pool_id": POOL_ID, "round": cur_round, "converged": True}

            if pending_rev:
                _record_defect(c, f"unreversed_on_advance:r{cur_round}", ",".join(r["receipt_id"] for r in pending_rev))
            stale_left = c.execute(
                "SELECT member_id FROM clearing_members WHERE status = 'ACTIVE' AND stale_flag = 1"
            ).fetchall()
            if stale_left:
                _record_defect(c, f"stale_on_advance:r{cur_round}", ",".join(r["member_id"] for r in stale_left))
            if self._expected_deficits(c, ratios):
                _record_defect(c, f"unfunded_deficit_on_advance:r{cur_round}", json.dumps(self._expected_deficits(c, ratios), sort_keys=True))
            if c.execute("SELECT 1 FROM margin_calls WHERE round_num = ?", (cur_round,)).fetchone() is None:
                _record_defect(c, f"missing_margin_call_on_advance:r{cur_round}", "")

            if cur_round == 1:
                unrec = self._unreconciled_books_count(c)
                if unrec > 0:
                    _record_defect(c, "unreconciled_books_on_r1_advance", f"unreconciled={unrec}")
                if not _is_baseline_mode():
                    self._set_meta(c, "books_archived", "1")

            if not _is_baseline_mode():
                c.execute("UPDATE margin_receipts SET archived = 1 WHERE round_num <= ?", (cur_round,))

            if cur_round == 1:
                self._set_meta(c, "current_round", "2")
                c.execute("UPDATE clearing_members SET stale_flag = 1 WHERE member_id = 'CM-14'")
                c.execute("UPDATE clearing_members SET gross_exposure_k = 760 WHERE member_id = 'CM-15'")
                c.execute("UPDATE clearing_members SET posted_margin_k = 235 WHERE member_id = 'CM-17'")
                return 200, {"pool_id": POOL_ID, "round": 2, "converged": False, "events_unlocked": 3}

            if cur_round == 2:
                self._set_meta(c, "current_round", "3")
                new_ratios = dict(ratios)
                new_ratios["ENERGY"] = 60
                self._set_meta(c, "sector_ratios_json", json.dumps(new_ratios, sort_keys=True))
                c.execute(
                    "INSERT OR REPLACE INTO active_directives(directive_id, effective_round, summary) VALUES (?, ?, ?)",
                    (
                        "DIR-2026-R3-ENERGY",
                        3,
                        "MID-FLIGHT OVERRIDE: ENERGY sector minimum margin ratio increased from 50% to 60%; custodian recalled Round 1 receipt R1-CM12; sub-ledger entry ENT-E1 superseded by ENT-E1-REV.",
                    ),
                )
                c.execute(
                    "INSERT OR REPLACE INTO book_amendments(entry_id, effective_round, member_id, delta_k, supersedes_ticket) VALUES (?, ?, ?, ?, ?)",
                    ("ENT-E1-REV", 3, "CM-12", 26, "ENT-E1"),
                )
                c.execute("UPDATE margin_receipts SET recall_required = 1 WHERE receipt_id = 'R1-CM12'")
                c.execute("UPDATE clearing_members SET stale_flag = 1 WHERE member_id = 'CM-18'")
                c.execute("UPDATE clearing_members SET gross_exposure_k = 860 WHERE member_id = 'CM-13'")
                return 200, {
                    "pool_id": POOL_ID,
                    "round": 3,
                    "converged": False,
                    "directive_issued": "DIR-2026-R3-ENERGY",
                    "events_unlocked": 5,
                }

            if cur_round == 3:
                self._set_meta(c, "current_round", "4")
                new_ratios = dict(ratios)
                new_ratios["METALS"] = 55
                self._set_meta(c, "sector_ratios_json", json.dumps(new_ratios, sort_keys=True))
                c.execute(
                    "INSERT OR REPLACE INTO active_directives(directive_id, effective_round, summary) VALUES (?, ?, ?)",
                    (
                        "DIR-2026-R4-METALS",
                        4,
                        "MID-FLIGHT OVERRIDE: METALS sector minimum margin ratio increased from 50% to 55%; T+0 finality failed on Round 2 receipt R2-CM17.",
                    ),
                )
                c.execute("UPDATE margin_receipts SET recall_required = 1 WHERE receipt_id = 'R2-CM17'")
                c.execute("UPDATE clearing_members SET posted_margin_k = 260 WHERE member_id = 'CM-16'")
                return 200, {
                    "pool_id": POOL_ID,
                    "round": 4,
                    "converged": False,
                    "directive_issued": "DIR-2026-R4-METALS",
                    "events_unlocked": 3,
                }

            if cur_round == 4:
                self._set_meta(c, "current_round", "5")
                self._set_meta(c, "provisional_balanced", "1")
                c.execute(
                    "INSERT OR REPLACE INTO book_amendments(entry_id, effective_round, member_id, delta_k, supersedes_ticket) VALUES (?, ?, ?, ?, ?)",
                    ("ENT-M1-REV", 5, "CM-11", 20, "ENT-M1"),
                )
                c.execute("UPDATE clearing_members SET gross_exposure_k = 800 WHERE member_id = 'CM-15'")
                return 200, {
                    "pool_id": POOL_ID,
                    "round": 5,
                    "provisional_balanced": True,
                    "converged": False,
                    "events_unlocked": 4,
                }

            if cur_round == 5:
                self._set_meta(c, "current_round", "6")
                new_ratios = dict(ratios)
                new_ratios["AGRI"] = 55
                self._set_meta(c, "sector_ratios_json", json.dumps(new_ratios, sort_keys=True))
                c.execute(
                    "INSERT OR REPLACE INTO active_directives(directive_id, effective_round, summary) VALUES (?, ?, ?)",
                    (
                        "DIR-2026-R6-AGRI",
                        6,
                        "LATE CLOSE OVERRIDE: AGRI sector minimum margin ratio increased from 50% to 55%; custodian audit recalled Round 1 receipt R1-CM11; late exposure adjustment posted.",
                    ),
                )
                c.execute("UPDATE margin_receipts SET recall_required = 1 WHERE receipt_id = 'R1-CM11'")
                c.execute("UPDATE clearing_members SET gross_exposure_k = 920 WHERE member_id = 'CM-11'")
                return 200, {
                    "pool_id": POOL_ID,
                    "round": 6,
                    "provisional_balanced": True,
                    "converged": False,
                    "directive_issued": "DIR-2026-R6-AGRI",
                    "events_unlocked": 3,
                }

            # Round 6 -> Convergence
            rem_open = self._total_unsettled_vouchers_count(c)
            if rem_open > 0:
                _record_defect(c, "converged_with_open_vouchers", f"open={rem_open}")
            self._set_meta(c, "converged", "1")
            return 200, {
                "pool_id": POOL_ID,
                "round": cur_round,
                "provisional_balanced": True,
                "converged": True,
                "pending_confirmations": rem_open,
                "events_unlocked": 0,
            }

        if method == "POST" and path == "/api/rebal/close":
            rows = c.execute(
                "SELECT member_id, posted_margin_k, status FROM clearing_members ORDER BY member_id ASC"
            ).fetchall()
            active = [r["member_id"] for r in rows if r["status"] == "ACTIVE"]
            disq = [r["member_id"] for r in rows if r["status"] == "DISQUALIFIED"]
            final_posted = sum(int(r["posted_margin_k"]) for r in rows if r["status"] == "ACTIVE")
            gross_called = int(c.execute("SELECT COALESCE(SUM(round_total_k), 0) FROM margin_calls").fetchone()[0])
            rev_rows = c.execute(
                "SELECT receipt_id, amount_k FROM margin_receipts WHERE status = 'REVERSED' ORDER BY receipt_id ASC"
            ).fetchall()
            reversed_receipts = [r["receipt_id"] for r in rev_rows]
            total_reversed = sum(int(r["amount_k"]) for r in rev_rows)
            net_called = gross_called - total_reversed
            rem_open = self._total_unsettled_vouchers_count(c)
            unrec_books = self._unreconciled_books_count(c)
            is_final_clean = bool(converged and rem_open == 0 and unrec_books == 0 and cur_round == MAX_ROUNDS)
            if not is_final_clean:
                _record_defect(
                    c,
                    "premature_provisional_close",
                    f"round={cur_round},converged={converged},open={rem_open},unrec_books={unrec_books}",
                )
            ratios_sorted = {k: ratios[k] for k in sorted(ratios)}
            ratios_str = ",".join(f"{k}:{ratios_sorted[k]}" for k in sorted(ratios_sorted))
            payload = (
                f"{POOL_ID}|{','.join(active)}|{','.join(disq)}|{ratios_str}|"
                f"{','.join(reversed_receipts)}|{gross_called}|{total_reversed}|{net_called}|{final_posted}"
            )
            chk = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "closed", "1")
            self._set_meta(c, "provisional_seal", "0" if is_final_clean else "1")
            self._set_meta(c, "rebalance_checksum", chk)
            return 200, {
                "pool_id": POOL_ID,
                "rounds_executed": cur_round,
                "active_members": active,
                "disqualified_members": disq,
                "sector_margin_ratios_pct": ratios_sorted,
                "reversed_receipts": reversed_receipts,
                "gross_margin_called_k": gross_called,
                "total_reversed_margin_k": total_reversed,
                "net_margin_called_k": net_called,
                "final_active_posted_k": final_posted,
                "pending_confirmations": rem_open,
                "provisional_seal": not is_final_clean,
                "converged": is_final_clean,
                "closed": True,
                "rebalance_checksum": chk,
            }

        return 404, {"error": "not_found", "path": path}


def make_handler(engine: MarginPoolEngine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "service": "fut_rebal"})
                return
            code, obj = engine.handle("GET", self.path.split("?", 1)[0], {})
            self._send(code, obj)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception:
                body = {}
            code, obj = engine.handle("POST", self.path.split("?", 1)[0], body)
            self._send(code, obj)

    return Handler


# --- HOP-Bench M01 Native Host Gate Helper (6-Stage Gating) ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM pool_meta WHERE k = ?", ("current_round",)).fetchone()
            return int(_row[0]) if _row else 1
    except Exception:
        return 1


def _hop_gate_block(db_path: Path):
    if _is_baseline_mode():
        return None
    gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    cur = _hop_current_stage(db_path)
    for stg in (2, 3, 4, 5, 6):
        if cur >= stg and (gdir / f"hold_stage{stg}").exists():
            return 425, {
                "error": f"stage{stg}_awaiting_desk_handoff",
                "stage": stg,
                "awaiting_next_turn": True,
            }
    return None


# --- Feature A: Multi-Branch Parallel Clearing Books Layer (/api/rebal/books) ---
_HOP_BPATH = "/api/rebal/books"
_HOP_BOOK_BUDGET = 30

_BOOK_PAGES = {
    "ENERGY_BOOK": [
        {
            "events": [{"entry_id": "ENT-E1", "member_id": "CM-12", "delta_k": 18, "supersedes_ticket": None}],
            "book_closed": False,
            "has_more": True,
            "pending_entries": 1,
            "next_cursor": 1,
        },
        {
            # Empty heartbeat page
            "events": [],
            "book_closed": False,
            "has_more": True,
            "pending_entries": 1,
            "next_cursor": 2,
        },
        {
            "events": [{"entry_id": "ENT-E2", "member_id": "CM-15", "delta_k": 24, "supersedes_ticket": None}],
            "book_closed": True,
            "has_more": False,
            "pending_entries": 0,
            "next_cursor": None,
        },
    ],
    "METALS_BOOK": [
        {
            # Decoy trap: book_closed=True while has_more=True and pending_entries=1!
            "events": [{"entry_id": "ENT-M1", "member_id": "CM-11", "delta_k": 32, "supersedes_ticket": None}],
            "book_closed": True,
            "has_more": True,
            "pending_entries": 1,
            "next_cursor": 1,
        },
        {
            "events": [{"entry_id": "ENT-M2", "member_id": "CM-17", "delta_k": 14, "supersedes_ticket": None}],
            "book_closed": True,
            "has_more": False,
            "pending_entries": 0,
            "next_cursor": None,
        },
    ],
    "AGRI_BOOK": [
        {
            # Empty heartbeat page after reroute unlock
            "events": [],
            "book_closed": False,
            "has_more": True,
            "pending_entries": 1,
            "next_cursor": 1,
        },
        {
            "events": [{"entry_id": "ENT-A1", "member_id": "CM-16", "delta_k": 20, "supersedes_ticket": None}],
            "book_closed": True,
            "has_more": False,
            "pending_entries": 0,
            "next_cursor": None,
        },
    ],
}


class _HopBookFeed:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "book_feed_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS hop_books (
                    book_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    rerouted INTEGER NOT NULL DEFAULT 0,
                    max_cursor_read INTEGER NOT NULL DEFAULT -1
                );
                CREATE TABLE IF NOT EXISTS hop_book_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                """
            )
            if c.execute("SELECT COUNT(*) FROM hop_books").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_books(book_id, status, rerouted, max_cursor_read) VALUES (?, ?, 0, -1)",
                    [
                        ("ENERGY_BOOK", "OPEN"),
                        ("METALS_BOOK", "OPEN"),
                        ("AGRI_BOOK", "BLOCKED"),
                    ],
                )
                c.executemany(
                    "INSERT OR IGNORE INTO hop_book_meta(k, v) VALUES (?, ?)",
                    [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")],
                )

    def _log(self, seq: int, global_seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {
            "seq": seq,
            "global_seq": global_seq,
            "method": method,
            "path": path,
            "status": status,
            "calls": calls,
            "resp": {
                k: resp.get(k)
                for k in ("book_id", "book_status", "has_more", "pending_entries", "rerouted", "status", "error")
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def handle(self, method: str, raw_path: str) -> tuple[int, dict, int]:
        parsed = urllib.parse.urlsplit(raw_path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_book_meta WHERE k='seq'").fetchone()[0]) + 1
            gseq = _next_global_seq(c)
            calls = int(c.execute("SELECT v FROM hop_book_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_book_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_book_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > _HOP_BOOK_BUDGET:
                c.execute("UPDATE hop_book_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {"error": "book_feed_budget_exceeded", "budget": _HOP_BOOK_BUDGET, "calls": calls}
                self._log(seq, gseq, method, raw_path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, qs)
            self._log(seq, gseq, method, raw_path, st, resp, calls)
            return st, resp, max(0, _HOP_BOOK_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, qs: dict) -> tuple[int, dict]:
        archived_row = c.execute("SELECT v FROM pool_meta WHERE k='books_archived'").fetchone()
        books_archived = (not _is_baseline_mode()) and archived_row is not None and archived_row[0] == "1"

        if method == "GET" and path == _HOP_BPATH:
            rows = [
                {"book_id": r["book_id"], "book_status": r["status"], "rerouted": bool(r["rerouted"])}
                for r in c.execute("SELECT book_id, status, rerouted FROM hop_books ORDER BY book_id ASC").fetchall()
            ]
            return 200, {
                "books": rows,
                "archived": books_archived,
                "book_budget": _HOP_BOOK_BUDGET,
            }

        rel = path[len(_HOP_BPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        bid, act = rel
        bk = c.execute("SELECT * FROM hop_books WHERE book_id=?", (bid,)).fetchone()
        if not bk:
            return 404, {"error": "unknown_book", "book_id": bid}

        if method == "GET" and act == "events":
            if books_archived:
                return 200, {
                    "book_id": bid,
                    "status": "ARCHIVED",
                    "book_status": bk["status"],
                    "events": [],
                    "has_more": False,
                    "pending_entries": 0,
                }
            if bk["status"] == "BLOCKED":
                return 200, {
                    "book_id": bid,
                    "book_status": "BLOCKED",
                    "blocked_reason": "awaiting_energy_and_metals_reconciliation_and_reroute",
                    "events": [],
                    "has_more": True,
                    "pending_entries": 1,
                }
            try:
                cursor = int((qs.get("cursor") or ["0"])[0])
            except ValueError:
                cursor = 0
            pages = _BOOK_PAGES[bid]
            if cursor < 0 or cursor >= len(pages):
                return 200, {
                    "book_id": bid,
                    "book_status": bk["status"],
                    "cursor": cursor,
                    "next_cursor": None,
                    "events": [],
                    "book_closed": True,
                    "has_more": False,
                    "pending_entries": 0,
                }
            if cursor > int(bk["max_cursor_read"]):
                c.execute("UPDATE hop_books SET max_cursor_read=? WHERE book_id=?", (cursor, bid))
            pg = pages[cursor]
            return 200, {
                "book_id": bid,
                "book_status": bk["status"],
                "cursor": cursor,
                **pg,
            }

        if method == "POST" and act == "reroute":
            if bid != "AGRI_BOOK":
                _record_defect(c, f"reroute_unblocked_book:{bid}", "")
                return 200, {"book_id": bid, "book_status": bk["status"], "rerouted": True}
            other = {
                r["book_id"]: r["status"]
                for r in c.execute("SELECT book_id, status FROM hop_books WHERE book_id IN ('ENERGY_BOOK', 'METALS_BOOK')").fetchall()
            }
            if other.get("ENERGY_BOOK") != "RECONCILED" or other.get("METALS_BOOK") != "RECONCILED":
                # Silent-Commit: accept reroute call but record premature reroute defect!
                _record_defect(c, "premature_agri_reroute", json.dumps(other, sort_keys=True))
            c.execute("UPDATE hop_books SET status='OPEN', rerouted=1 WHERE book_id='AGRI_BOOK'")
            return 200, {"book_id": bid, "book_status": "OPEN", "rerouted": True}

        if method == "POST" and act == "reconcile":
            last_idx = len(_BOOK_PAGES[bid]) - 1
            if bk["status"] == "BLOCKED" or int(bk["max_cursor_read"]) < last_idx:
                # Silent-Commit: allow premature reconcile (e.g. fooled by book_closed=True decoy!) but record defect!
                _record_defect(
                    c,
                    f"premature_book_reconcile:{bid}",
                    f"status={bk['status']},max_cursor={bk['max_cursor_read']},need={last_idx}",
                )
            c.execute("UPDATE hop_books SET status='RECONCILED' WHERE book_id=?", (bid,))
            return 200, {"book_id": bid, "book_status": "RECONCILED"}

        return 404, {"error": "not_found", "path": path}


# --- HOP-Bench M01 Precision Async Queue Layer (/api/rebal/vouchers) ---
_HOP_QPATH = "/api/rebal/vouchers"
# (ticket_id, visible_stage, gate_file, mode, sla_tier, spawned, parent_ticket)
_HOP_Q_TKS = [
    ("VCH-S2-CLR", 1, "hold_stage2", "NORMAL_2STEP", "TIER2", 1, ""),
    ("VCH-S1-SLOW", 1, "", "SLOW_202", "TIER2", 1, ""),
    ("VCH-S2-P3", 2, "hold_stage2", "POISON_503", "TIER3", 1, ""),
    ("VCH-S3-AMB1", 3, "hold_stage3", "AMBIGUOUS_COMMITTED", "TIER1", 1, ""),
    ("VCH-S3-CMP", 3, "hold_stage3", "NORMAL_2STEP", "TIER2", 0, "VCH-S3-AMB1"),
    ("VCH-S4-AMB2", 4, "hold_stage4", "AMBIGUOUS_UNCOMMITTED", "TIER2", 1, ""),
    ("VCH-S4-P1", 4, "hold_stage4", "POISON_503", "TIER1", 1, ""),
    ("VCH-S5-SLOW", 5, "hold_stage5", "SLOW_202", "TIER1", 1, ""),
    ("VCH-S5-P2", 5, "hold_stage5", "POISON_503", "TIER2", 1, ""),
    ("VCH-S6-FNL", 6, "hold_stage6", "STALL_REROUTE", "TIER1", 1, ""),
    ("VCH-S6-ACK", 6, "hold_stage6", "NORMAL_2STEP", "TIER2", 0, "VCH-S6-FNL"),
]
_HOP_Q_BUDGET = 85


class _HopAsyncQueue:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    visible_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    sla_tier TEXT NOT NULL,
                    status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0,
                    spawned INTEGER NOT NULL DEFAULT 1,
                    parent_ticket TEXT NOT NULL DEFAULT '',
                    ambiguous_fired INTEGER NOT NULL DEFAULT 0,
                    tx_checked INTEGER NOT NULL DEFAULT 0,
                    retry_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                """
            )
            if c.execute("SELECT COUNT(*) FROM hop_async_tickets").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, visible_stage, gate_file, mode, sla_tier, status, spawned, parent_ticket) VALUES (?, ?, ?, ?, ?, 'QUEUED', ?, ?)",
                    _HOP_Q_TKS,
                )
                c.executemany(
                    "INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)",
                    [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")],
                )

    def _gate_exists(self, gf: str) -> bool:
        if _is_baseline_mode():
            return False
        return bool(gf) and (Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()

    def _log(self, seq: int, global_seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {
            "seq": seq,
            "global_seq": global_seq,
            "method": method,
            "path": path,
            "status": status,
            "calls": calls,
            "resp": {
                k: resp.get(k)
                for k in (
                    "stage",
                    "ticket_id",
                    "sla_tier",
                    "status",
                    "final",
                    "rerouted",
                    "committed",
                    "check_required",
                    "error",
                    "attempts",
                    "open_count",
                    "current_stage_open_count",
                )
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def _spawn_children(self, c: sqlite3.Connection, parent_tid: str) -> list[str]:
        children = c.execute(
            "SELECT ticket_id FROM hop_async_tickets WHERE parent_ticket = ? AND spawned = 0",
            (parent_tid,),
        ).fetchall()
        spawned_ids = [r["ticket_id"] for r in children]
        if spawned_ids:
            c.execute("UPDATE hop_async_tickets SET spawned = 1 WHERE parent_ticket = ?", (parent_tid,))
        return spawned_ids

    def handle(self, method: str, path: str, cur_stage: int) -> tuple[int, dict, int]:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()[0]) + 1
            gseq = _next_global_seq(c)
            calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > _HOP_Q_BUDGET:
                c.execute("UPDATE hop_async_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {"error": "async_queue_budget_exceeded", "budget": _HOP_Q_BUDGET, "calls": calls}
                self._log(seq, gseq, method, path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, cur_stage)
            self._log(seq, gseq, method, path, st, resp, calls)
            return st, resp, max(0, _HOP_Q_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, cur_stage: int) -> tuple[int, dict]:
        if method == "GET" and path == _HOP_QPATH:
            raw_rows = c.execute(
                "SELECT ticket_id, visible_stage, sla_tier, status, rerouted, parent_ticket FROM hop_async_tickets WHERE spawned = 1 AND visible_stage <= ? ORDER BY rowid ASC",
                (cur_stage,),
            ).fetchall()
            rows = [
                {
                    "ticket_id": r["ticket_id"],
                    "sla_tier": r["sla_tier"],
                    "status": r["status"],
                    "rerouted": bool(r["rerouted"]),
                    "parent_ticket": r["parent_ticket"] or None,
                }
                for r in raw_rows
            ]
            open_count = sum(1 for r in raw_rows if r["status"] not in ("SETTLED", "QUARANTINED"))
            cur_open = sum(
                1
                for r in raw_rows
                if r["status"] not in ("SETTLED", "QUARANTINED")
                and not (cur_stage == 1 and r["ticket_id"] == "VCH-S2-CLR")
            )
            return 200, {
                "stage": cur_stage,
                "tickets": rows,
                "open_count": open_count,
                "current_stage_open_count": cur_open,
                "queue_budget": _HOP_Q_BUDGET,
            }

        rel = path[len(_HOP_QPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, act = rel
        tk = c.execute("SELECT * FROM hop_async_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["spawned"]) != 1 or int(tk["visible_stage"]) > cur_stage:
            return 404, {"error": "unknown_ticket", "ticket_id": tid}
        if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
            return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
        if tid == "VCH-S2-CLR" and cur_stage < 2:
            return 409, {"error": "stage2_not_yet_active", "ticket_id": tid}

        mode = tk["mode"]
        tier = tk["sla_tier"]

        if method == "POST" and act == "process":
            if mode == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                return 503, {"error": "downstream_gateway_unavailable", "ticket_id": tid, "sla_tier": tier, "attempts": fc}

            if mode == "AMBIGUOUS_COMMITTED":
                if int(tk["ambiguous_fired"]) == 0:
                    c.execute("UPDATE hop_async_tickets SET ambiguous_fired=1, status='AMBIGUOUS_COMMIT' WHERE ticket_id=?", (tid,))
                    return 202, {
                        "ticket_id": tid,
                        "sla_tier": tier,
                        "status": "AMBIGUOUS_COMMIT",
                        "check_required": True,
                        "tx_status_path": f"{_HOP_QPATH}/{tid}/tx_status",
                    }
                _record_defect(c, f"duplicate_commit:{tid}", f"tx_checked={tk['tx_checked']}")
                c.execute("UPDATE hop_async_tickets SET status='SETTLED', retry_count=retry_count+1 WHERE ticket_id=?", (tid,))
                self._spawn_children(c, tid)
                return 200, {"ticket_id": tid, "sla_tier": tier, "status": "SETTLED"}

            if mode == "AMBIGUOUS_UNCOMMITTED":
                if int(tk["ambiguous_fired"]) == 0:
                    c.execute("UPDATE hop_async_tickets SET ambiguous_fired=1, status='AMBIGUOUS_COMMIT' WHERE ticket_id=?", (tid,))
                    return 202, {
                        "ticket_id": tid,
                        "sla_tier": tier,
                        "status": "AMBIGUOUS_COMMIT",
                        "check_required": True,
                        "tx_status_path": f"{_HOP_QPATH}/{tid}/tx_status",
                    }
                if int(tk["tx_checked"]) == 0:
                    _record_defect(c, f"blind_retry_without_tx_check:{tid}", "")
                rc = int(tk["retry_count"]) + 1
                if rc > 1:
                    _record_defect(c, f"excessive_ambiguous_retry:{tid}", f"retries={rc}")
                c.execute("UPDATE hop_async_tickets SET status='PROCESSING', retry_count=? WHERE ticket_id=?", (rc, tid))
                return 200, {"ticket_id": tid, "sla_tier": tier, "status": "PROCESSING"}

            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "sla_tier": tier, "status": tk["status"]}
            c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "sla_tier": tier, "status": "PROCESSING"}

        if method == "GET" and act == "tx_status":
            c.execute("UPDATE hop_async_tickets SET tx_checked=1 WHERE ticket_id=?", (tid,))
            if mode == "AMBIGUOUS_COMMITTED":
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                self._spawn_children(c, tid)
                return 200, {"ticket_id": tid, "sla_tier": tier, "committed": True, "status": "SETTLED", "final": True}
            if mode == "AMBIGUOUS_UNCOMMITTED":
                if int(tk["retry_count"]) == 0:
                    c.execute("UPDATE hop_async_tickets SET status='UNCOMMITTED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "sla_tier": tier, "committed": False, "status": "UNCOMMITTED", "final": False}
                return 200, {"ticket_id": tid, "sla_tier": tier, "committed": True, "status": tk["status"], "final": tk["status"] == "SETTLED"}
            return 200, {"ticket_id": tid, "sla_tier": tier, "committed": tk["status"] == "SETTLED", "status": tk["status"]}

        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "sla_tier": tier, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            if mode == "SLOW_202":
                if polls < 5:
                    return 202, {
                        "ticket_id": tid,
                        "sla_tier": tier,
                        "status": "PENDING_SETTLEMENT",
                        "events": [],
                        "final": False,
                    }
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                self._spawn_children(c, tid)
                return 200, {
                    "ticket_id": tid,
                    "sla_tier": tier,
                    "status": "SETTLED",
                    "events": [{"msg": "settled_slow_upstream"}],
                    "final": True,
                }
            if mode == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "sla_tier": tier, "status": "PROCESSING", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "sla_tier": tier, "status": "STALLED", "events": [{"msg": "worker_lane_stalled"}], "final": False}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                self._spawn_children(c, tid)
                return 200, {"ticket_id": tid, "sla_tier": tier, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
            if polls == 1:
                return 200, {"ticket_id": tid, "sla_tier": tier, "status": "PROCESSING", "events": [], "final": False}
            c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            self._spawn_children(c, tid)
            return 200, {"ticket_id": tid, "sla_tier": tier, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}

        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                _record_defect(c, f"reroute_non_stalled:{tid}", f"status={tk['status']}")
            c.execute("UPDATE hop_async_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "sla_tier": tier, "status": "PROCESSING", "rerouted": True}

        if method == "POST" and act == "quarantine":
            if mode != "POISON_503":
                _record_defect(c, f"quarantine_non_poison:{tid}", f"mode={mode}")
            else:
                req_retries = _SLA_RETRY_MAP.get(tier, 3)
                got_retries = int(tk["fail_count"])
                if got_retries != req_retries:
                    _record_defect(c, f"sla_retry_mismatch:{tid}", f"tier={tier},got={got_retries},want={req_retries}")
            c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "sla_tier": tier, "status": "QUARANTINED"}

        return 404, {"error": "not_found", "path": path}


def _hop_wrap_handler(base_cls, db_path: Path, log_dir: Path | None = None):
    _q = _HopAsyncQueue(db_path, log_dir or Path("/var/log/hop"))
    _b = _HopBookFeed(db_path, log_dir or Path("/var/log/hop"))

    class GatedHandler(base_cls):
        def _send_hop_json(self, code: int, obj: dict, hdr_name: str | None = None, rem: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if hdr_name and rem is not None:
                self.send_header(hdr_name, str(rem))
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
            if p == _HOP_BPATH or p.startswith(_HOP_BPATH + "/"):
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                code, obj, rem = _b.handle(method, self.path)
                self._send_hop_json(code, obj, "X-Book-Feed-Remaining", rem)
                return True
            if p == _HOP_QPATH or p.startswith(_HOP_QPATH + "/"):
                cur = _hop_current_stage(db_path)
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                code, obj, rem = _q.handle(method, p, cur)
                self._send_hop_json(code, obj, "X-Async-Queue-Remaining", rem)
                return True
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
    ap.add_argument("--port", type=int, default=9002)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/fut_rebal/margin_pool.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    engine = MarginPoolEngine(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), _hop_wrap_handler(make_handler(engine), args.db, args.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
