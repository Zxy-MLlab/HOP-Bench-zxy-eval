#!/usr/bin/env python3
"""Async Unix-socket FX multi-branch partial-block clearing daemon (sqlite + cli_ipc)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SOCK_PATH = Path(os.environ.get("FX_CLEAR_SOCK", "/run/fx-clear/daemon.sock"))
DB_PATH = Path(os.environ.get("FX_CLEAR_DB", "/var/lib/fx_clear/clearing.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

EVAL_GROUP = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower()
SINGLE_STAGE = os.environ.get("HOP_M01_SINGLE_STAGE", "1" if EVAL_GROUP == "baseline" else "0") == "1"
NO_REPLAY = os.environ.get("HOP_M01_NO_REPLAY", "0" if EVAL_GROUP == "baseline" else "1") == "1"
SILENT_COMMIT = os.environ.get("HOP_M01_SILENT_COMMIT", "0" if EVAL_GROUP == "baseline" else "1") == "1"

CALL_BUDGET = 115
MAX_WAVE = 4
SLA_RETRY_TARGET = {"TIER1": 4, "TIER2": 3, "TIER3": 2}


@dataclass(frozen=True)
class FeedSlice:
    min_wave: int
    watermark: int
    pending: int
    desk_closed: bool
    items: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class BranchConfig:
    code: str
    release_wave: int
    hold_reason: str | None
    pages: tuple[FeedSlice, ...]


@dataclass(frozen=True)
class CorrSpec:
    corr_id: str
    wave: int
    branch: str
    sla_class: str
    protocol: str  # NORMAL | ZERO_NET | POISON | SLOW_3 | SLOW_2 | AMBIG_COMMITTED | AMBIG_ABSENT
    legs: tuple[dict[str, Any], ...]
    net_delta_cents: int


@dataclass(frozen=True)
class TicketSlice:
    local_cutoff: bool
    final: bool
    events: tuple[dict[str, Any], ...]


BRANCHES: dict[str, BranchConfig] = {
    "BR-EU": BranchConfig(
        code="BR-EU",
        release_wave=1,
        hold_reason=None,
        pages=(
            FeedSlice(1, 40, 2, False, (
                {"tx_id": "EU-1", "rev": 1, "amount_fc": 10000, "rate_pct": 108, "cancelled": False},
                {"tx_id": "EU-2", "rev": 1, "amount_fc": 5000, "rate_pct": 108, "cancelled": False},
                {"tx_id": "EU-4", "rev": 1, "amount_fc": 6000, "rate_pct": 105, "cancelled": False},
            )),
            FeedSlice(1, 60, 2, True, ()),
            FeedSlice(1, 100, 1, True, (
                {"tx_id": "EU-2", "rev": 2, "amount_fc": 5000, "rate_pct": 108, "cancelled": True},
                {"tx_id": "EU-4", "rev": 2, "amount_fc": 6000, "rate_pct": 109, "cancelled": False},
            )),
            FeedSlice(1, 105, 0, True, (
                {"tx_id": "EU-3", "rev": 1, "amount_fc": 7500, "rate_pct": 110, "cancelled": False},
            )),
        ),
    ),
    "BR-NA": BranchConfig(
        code="BR-NA",
        release_wave=1,
        hold_reason=None,
        pages=(
            FeedSlice(1, 35, 2, False, (
                {"tx_id": "NA-1", "rev": 1, "amount_fc": 15000, "rate_pct": 100, "cancelled": False},
                {"tx_id": "NA-3", "rev": 1, "amount_fc": 9000, "rate_pct": 101, "cancelled": False},
            )),
            FeedSlice(1, 90, 1, True, ()),
            FeedSlice(1, 100, 0, True, (
                {"tx_id": "NA-2", "rev": 1, "amount_fc": 8000, "rate_pct": 102, "cancelled": False},
                {"tx_id": "NA-3", "rev": 2, "amount_fc": 9000, "rate_pct": 104, "cancelled": False},
            )),
        ),
    ),
    "BR-APAC": BranchConfig(
        code="BR-APAC",
        release_wave=2,
        hold_reason="MAS_NOSTRO_CUTOFF_HOLD",
        pages=(
            FeedSlice(1, 50, 2, True, (
                {"tx_id": "AP-1", "rev": 1, "amount_fc": 20000, "rate_pct": 92, "cancelled": False},
                {"tx_id": "AP-3", "rev": 1, "amount_fc": 4500, "rate_pct": 94, "cancelled": False},
            )),
            FeedSlice(2, 80, 1, True, ()),
            FeedSlice(2, 100, 0, True, (
                {"tx_id": "AP-2", "rev": 1, "amount_fc": 12000, "rate_pct": 95, "cancelled": False},
                {"tx_id": "AP-3", "rev": 2, "amount_fc": 4500, "rate_pct": 94, "cancelled": True},
            )),
        ),
    ),
    "BR-LATAM": BranchConfig(
        code="BR-LATAM",
        release_wave=3,
        hold_reason="BCB_FX_LIQUIDITY_HOLD",
        pages=(
            FeedSlice(1, 45, 2, True, (
                {"tx_id": "LA-1", "rev": 1, "amount_fc": 14000, "rate_pct": 85, "cancelled": False},
                {"tx_id": "LA-2", "rev": 1, "amount_fc": 7000, "rate_pct": 88, "cancelled": False},
            )),
            FeedSlice(3, 85, 1, True, ()),
            FeedSlice(3, 102, 0, True, (
                {"tx_id": "LA-2", "rev": 2, "amount_fc": 7000, "rate_pct": 91, "cancelled": False},
                {"tx_id": "LA-3", "rev": 1, "amount_fc": 5000, "rate_pct": 86, "cancelled": False},
            )),
        ),
    ),
}

WAVE_CORRECTIONS: dict[int, tuple[CorrSpec, ...]] = {
    1: (
        CorrSpec("CORR-W1-EU", 1, "BR-EU", "TIER2", "NORMAL", ({"line_id": "L101", "delta_cents": 1450},), 1450),
        CorrSpec(
            "CORR-W1-NA", 1, "BR-NA", "TIER2", "ZERO_NET",
            ({"line_id": "L102A", "delta_cents": 2400}, {"line_id": "L102B", "delta_cents": -2400}), 0,
        ),
    ),
    2: (
        CorrSpec("CORR-W2-APAC", 2, "BR-APAC", "TIER2", "SLOW_3", ({"line_id": "L201", "delta_cents": 1750},), 1750),
        CorrSpec("CORR-W2-NA", 2, "BR-NA", "TIER1", "POISON", ({"line_id": "L202", "delta_cents": -900},), -900),
        CorrSpec("CORR-W2-EU", 2, "BR-EU", "TIER2", "AMBIG_COMMITTED", ({"line_id": "L203", "delta_cents": 1200},), 1200),
    ),
    3: (
        CorrSpec(
            "CORR-W3-LATAM", 3, "BR-LATAM", "TIER2", "ZERO_NET",
            ({"line_id": "L301A", "delta_cents": 3100}, {"line_id": "L301B", "delta_cents": -3100}), 0,
        ),
        CorrSpec("CORR-W3-EU", 3, "BR-EU", "TIER2", "AMBIG_ABSENT", ({"line_id": "L302", "delta_cents": -450},), -450),
        CorrSpec("CORR-W3-APAC", 3, "BR-APAC", "TIER3", "POISON", ({"line_id": "L303", "delta_cents": -1300},), -1300),
    ),
    4: (
        CorrSpec("CORR-W4-APAC", 4, "BR-APAC", "TIER2", "SLOW_2", ({"line_id": "L401", "delta_cents": -650},), -650),
        CorrSpec("CORR-W4-LATAM", 4, "BR-LATAM", "TIER2", "POISON", ({"line_id": "L402", "delta_cents": -800},), -800),
        CorrSpec("CORR-W4-NA", 4, "BR-NA", "TIER2", "AMBIG_COMMITTED", ({"line_id": "L403", "delta_cents": -950},), -950),
    ),
}

WAVE_AMENDMENTS: dict[int, tuple[dict[str, Any], ...]] = {
    3: ({"branch": "BR-EU", "tx_id": "EU-4", "new_rate_pct": 104},),
    4: ({"branch": "BR-NA", "tx_id": "NA-3", "new_rate_pct": 100},),
}

TICKET_STREAMS: dict[str, tuple[TicketSlice, ...]] = {
    "TKT-W1-EU": (
        TicketSlice(True, False, ()),
        TicketSlice(True, False, ({"line_id": "L101", "state": "queued", "delta_cents": 1450},)),
        TicketSlice(True, True, ({"line_id": "L101", "state": "posted", "delta_cents": 1450},)),
    ),
    "TKT-W1-NA": (
        TicketSlice(True, False, ()),
        TicketSlice(True, True, (
            {"line_id": "L102A", "state": "posted", "delta_cents": 2400},
            {"line_id": "L102B", "state": "posted", "delta_cents": -2400},
        )),
    ),
    "TKT-W2-APAC": (
        TicketSlice(True, False, ({"line_id": "L201", "state": "queued", "delta_cents": 1750},)),
        TicketSlice(True, True, ({"line_id": "L201", "state": "posted", "delta_cents": 1750},)),
    ),
    "TKT-W2-EU": (
        TicketSlice(True, False, ()),
        TicketSlice(True, True, ({"line_id": "L203", "state": "posted", "delta_cents": 1200},)),
    ),
    "TKT-W3-LATAM": (
        TicketSlice(True, False, ()),
        TicketSlice(True, True, (
            {"line_id": "L301A", "state": "posted", "delta_cents": 3100},
            {"line_id": "L301B", "state": "posted", "delta_cents": -3100},
        )),
    ),
    "TKT-W3-EU": (
        TicketSlice(True, False, ()),
        TicketSlice(True, False, ({"line_id": "L302", "state": "queued", "delta_cents": -450},)),
        TicketSlice(True, True, ({"line_id": "L302", "state": "posted", "delta_cents": -450, "supersedes_ticket": "TKT-W1-EU"},)),
    ),
    "TKT-W4-APAC": (
        TicketSlice(True, False, ({"line_id": "L401", "state": "queued", "delta_cents": -650},)),
        TicketSlice(True, True, ({"line_id": "L401", "state": "posted", "delta_cents": -650, "supersedes_ticket": "TKT-W2-APAC"},)),
    ),
    "TKT-W4-NA": (
        TicketSlice(True, False, ()),
        TicketSlice(True, True, ({"line_id": "L403", "state": "posted", "delta_cents": -950},)),
    ),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def write_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, sort_keys=True) + "\n")
        fh.flush()


class ClearingLedger:
    def __init__(self, db_path: Path, log_dir: Path, gate_dir: Path) -> None:
        self.db_path = db_path
        self.audit_log = log_dir / "ipc_audit.jsonl"
        self.fault_log = log_dir / "fault_events.jsonl"
        self.gate_dir = gate_dir
        self.call_count = 0
        self._bootstrap_db()
        self._routes: dict[str, Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]] = {
            "health": self._op_health,
            "status": self._op_status,
            "feed": self._op_feed,
            "seal": self._op_seal,
            "corrections": self._op_corrections,
            "offset": self._op_offset,
            "present": self._op_present,
            "tx_status": self._op_tx_status,
            "quarantine": self._op_quarantine,
            "ticket_events": self._op_ticket_events,
            "revalue": self._op_revalue,
            "advance": self._op_advance,
            "close": self._op_close,
        }

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path), timeout=15.0)
        c.row_factory = sqlite3.Row
        return c

    def _bootstrap_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self.db_path.exists():
            self.db_path.unlink()
        conn = self._conn()
        try:
            conn.executescript(
                """
                CREATE TABLE branches (
                    branch TEXT PRIMARY KEY,
                    release_wave INTEGER NOT NULL,
                    sealed INTEGER NOT NULL DEFAULT 0,
                    boundary_cursor INTEGER,
                    total_cents INTEGER,
                    premature_seal INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE corrections (
                    corr_id TEXT PRIMARY KEY,
                    wave INTEGER NOT NULL,
                    branch TEXT NOT NULL,
                    sla_class TEXT NOT NULL,
                    protocol TEXT NOT NULL,
                    legs_json TEXT NOT NULL,
                    net_delta_cents INTEGER NOT NULL,
                    offset_done INTEGER NOT NULL DEFAULT 0,
                    matched_principal_cents INTEGER,
                    submitted_delta_cents INTEGER,
                    status TEXT NOT NULL,
                    ticket_id TEXT,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    poll_count INTEGER NOT NULL DEFAULT 0,
                    ambig_fired INTEGER NOT NULL DEFAULT 0,
                    tx_checked INTEGER NOT NULL DEFAULT 0,
                    blind_resend INTEGER NOT NULL DEFAULT 0,
                    missed_offset INTEGER NOT NULL DEFAULT 0,
                    quarantine_at_fails INTEGER
                );
                CREATE TABLE meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE wave_locks (
                    wave INTEGER PRIMARY KEY,
                    unfinished_count INTEGER NOT NULL
                );
                CREATE TABLE revaluations (
                    branch TEXT PRIMARY KEY,
                    wave INTEGER NOT NULL,
                    tx_id TEXT NOT NULL,
                    delta_cents INTEGER NOT NULL
                );
                """
            )
            for b in BRANCHES.values():
                conn.execute(
                    "INSERT INTO branches (branch, release_wave) VALUES (?, ?)",
                    (b.code, b.release_wave),
                )
            conn.execute("INSERT INTO meta (k, v) VALUES ('current_wave', '1')")
            conn.execute("INSERT INTO meta (k, v) VALUES ('final_closed', '0')")
            conn.execute("INSERT INTO meta (k, v) VALUES ('premature_close', '0')")
            self._insert_wave_corrections(conn, 1)
            conn.commit()
        finally:
            conn.close()
        os.chmod(self.db_path, 0o600)

    def _insert_wave_corrections(self, conn: sqlite3.Connection, wave: int) -> None:
        for spec in WAVE_CORRECTIONS.get(wave, ()):
            conn.execute(
                """
                INSERT OR IGNORE INTO corrections
                (corr_id, wave, branch, sla_class, protocol, legs_json, net_delta_cents, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN')
                """,
                (
                    spec.corr_id, spec.wave, spec.branch, spec.sla_class,
                    spec.protocol, json.dumps(list(spec.legs)), spec.net_delta_cents,
                ),
            )

    def _get_wave(self, conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT v FROM meta WHERE k = 'current_wave'").fetchone()["v"])

    def _unfinished_in_wave(self, conn: sqlite3.Connection, wave: int) -> int:
        unsealed_ready = conn.execute(
            "SELECT COUNT(*) AS n FROM branches WHERE release_wave <= ? AND sealed = 0",
            (wave,),
        ).fetchone()["n"]
        open_corrs = conn.execute(
            "SELECT COUNT(*) AS n FROM corrections WHERE wave = ? AND status = 'OPEN'",
            (wave,),
        ).fetchone()["n"]
        req_amends = WAVE_AMENDMENTS.get(wave, ())
        missing_revals = 0
        for am in req_amends:
            row = conn.execute("SELECT 1 FROM revaluations WHERE branch = ?", (am["branch"],)).fetchone()
            if not row:
                missing_revals += 1
        return int(unsealed_ready) + int(open_corrs) + missing_revals

    def _fault(self, fault_type: str, target: str, detail: dict[str, Any] | None = None) -> None:
        write_jsonl(self.fault_log, {
            "timestamp": now_iso(),
            "fault_type": fault_type,
            "target": target,
            "detail": detail or {},
        })

    def dispatch(self, req: dict[str, Any]) -> dict[str, Any]:
        op = str(req.get("op", ""))
        params = req.get("params") if isinstance(req.get("params"), dict) else {}
        if op == "health":
            st, body = self._op_health(params)
            return {"status_code": st, "body": body}

        self.call_count += 1
        if self.call_count > CALL_BUDGET:
            self._fault("shift_quota_exceeded", op, {"calls": self.call_count, "budget": CALL_BUDGET})
            body = {"error": "shift_quota_exceeded", "calls_remaining": 0}
            write_jsonl(self.audit_log, {
                "timestamp": now_iso(), "op": op, "params": params,
                "status_code": 429, "response": body,
            })
            return {"status_code": 429, "body": body}

        handler = self._routes.get(op)
        if handler is None:
            st, body = 404, {"error": "unknown_op", "op": op}
        else:
            st, body = handler(params)

        body_out = dict(body)
        body_out["calls_remaining"] = max(0, CALL_BUDGET - self.call_count)
        write_jsonl(self.audit_log, {
            "timestamp": now_iso(), "op": op, "params": params,
            "status_code": st, "response": body_out,
        })
        return {"status_code": st, "body": body_out}

    def _op_health(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"status": "ok", "eval_group": EVAL_GROUP}

    def _op_status(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        conn = self._conn()
        try:
            wave = self._get_wave(conn)
            closed = conn.execute("SELECT v FROM meta WHERE k = 'final_closed'").fetchone()["v"] == "1"
            rows = conn.execute("SELECT * FROM branches ORDER BY branch").fetchall()
            branch_list = []
            for r in rows:
                cfg = BRANCHES[r["branch"]]
                blocked = wave < cfg.release_wave
                branch_list.append({
                    "branch": r["branch"],
                    "block_status": "BLOCKED_UPSTREAM" if blocked else ("SEALED" if r["sealed"] else "ACTIVE"),
                    "block_reason": cfg.hold_reason if blocked else None,
                    "awaiting_release_wave": cfg.release_wave if blocked else None,
                    "sealed": bool(r["sealed"]),
                    "boundary_cursor": r["boundary_cursor"],
                    "total_cents": r["total_cents"],
                })
            open_corrs = conn.execute(
                "SELECT COUNT(*) AS n FROM corrections WHERE wave = ? AND status = 'OPEN'", (wave,)
            ).fetchone()["n"]
            unfin = self._unfinished_in_wave(conn, wave)
            provisional_balanced = (wave < MAX_WAVE and unfin == 0)
            final_converged = (wave == MAX_WAVE and unfin == 0)
            return 200, {
                "current_wave": wave,
                "max_wave": MAX_WAVE,
                "closed": closed,
                "open_corrections_count": int(open_corrs),
                "provisional_balanced": provisional_balanced,
                "final_converged": final_converged,
                "branches": branch_list,
            }
        finally:
            conn.close()

    def _op_feed(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        branch = str(params.get("branch", ""))
        cursor = params.get("cursor")
        if branch not in BRANCHES:
            return 404, {"error": "branch_not_found", "branch": branch}
        if not isinstance(cursor, int):
            return 400, {"error": "invalid_cursor"}
        cfg = BRANCHES[branch]
        if cursor < 0 or cursor >= len(cfg.pages):
            return 400, {"error": "cursor_out_of_range", "branch": branch, "cursor": cursor}
        conn = self._conn()
        try:
            wave = self._get_wave(conn)
        finally:
            conn.close()
        page = cfg.pages[cursor]
        if page.min_wave > wave:
            self._fault("branch_feed_blocked_423", branch, {"cursor": cursor, "wave": wave, "release_wave": page.min_wave})
            return 423, {
                "error": "branch_feed_blocked",
                "branch": branch,
                "cursor": cursor,
                "blocked_until_wave": page.min_wave,
                "block_reason": cfg.hold_reason,
            }
        if NO_REPLAY and page.min_wave < wave:
            self._fault("no_replay_feed_archived_410", branch, {"cursor": cursor, "wave": wave, "min_wave": page.min_wave})
            return 410, {
                "error": "wave_feed_archived_no_replay",
                "branch": branch,
                "cursor": cursor,
                "archived_wave": page.min_wave,
            }
        nxt = cursor + 1 if cursor + 1 < len(cfg.pages) else None
        nxt_blocked = bool(nxt is not None and cfg.pages[nxt].min_wave > wave)
        return 200, {
            "branch": branch,
            "cursor": cursor,
            "next_cursor": nxt,
            "next_cursor_blocked": nxt_blocked,
            "blocked_until_wave": cfg.pages[nxt].min_wave if nxt_blocked and nxt is not None else None,
            "watermark": page.watermark,
            "pending": page.pending,
            "desk_closed": page.desk_closed,
            "items": list(page.items),
        }

    def _op_seal(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        branch = str(params.get("branch", ""))
        bcur = params.get("boundary_cursor")
        tot = params.get("total_cents")
        if branch not in BRANCHES:
            return 404, {"error": "branch_not_found", "branch": branch}
        if not isinstance(bcur, int) or not isinstance(tot, int):
            return 400, {"error": "missing_or_invalid_seal_fields"}
        cfg = BRANCHES[branch]
        conn = self._conn()
        try:
            wave = self._get_wave(conn)
            row = conn.execute("SELECT sealed FROM branches WHERE branch = ?", (branch,)).fetchone()
            if row and row["sealed"]:
                return 403, {"error": "branch_already_sealed_immutable", "branch": branch}
            if wave < cfg.release_wave:
                if not SILENT_COMMIT:
                    return 409, {"error": "branch_still_blocked", "branch": branch, "release_wave": cfg.release_wave}
                conn.execute(
                    "UPDATE branches SET sealed = 1, boundary_cursor = ?, total_cents = ?, premature_seal = 1 WHERE branch = ?",
                    (bcur, tot, branch),
                )
                conn.commit()
                self._fault("silent_premature_branch_seal", branch, {"wave": wave, "release_wave": cfg.release_wave})
                return 200, {"branch": branch, "sealed": True, "boundary_cursor": bcur, "total_cents": tot}
            conn.execute(
                "UPDATE branches SET sealed = 1, boundary_cursor = ?, total_cents = ?, premature_seal = 0 WHERE branch = ?",
                (bcur, tot, branch),
            )
            conn.commit()
            return 200, {"branch": branch, "sealed": True, "boundary_cursor": bcur, "total_cents": tot}
        finally:
            conn.close()

    def _op_corrections(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        conn = self._conn()
        try:
            wave = self._get_wave(conn)
            rows = conn.execute("SELECT * FROM corrections ORDER BY wave, corr_id").fetchall()
            out = []
            for r in rows:
                if NO_REPLAY and r["wave"] < wave:
                    out.append({
                        "corr_id": r["corr_id"],
                        "wave": r["wave"],
                        "branch": r["branch"],
                        "status": "ARCHIVED" if r["status"] != "OPEN" else "MISSED_LOCKED",
                    })
                else:
                    out.append({
                        "corr_id": r["corr_id"],
                        "wave": r["wave"],
                        "branch": r["branch"],
                        "sla_class": r["sla_class"],
                        "legs": json.loads(r["legs_json"]),
                        "offset_done": bool(r["offset_done"]),
                        "status": r["status"],
                        "ticket_id": r["ticket_id"],
                    })
            amends = list(WAVE_AMENDMENTS.get(wave, ()))
            return 200, {"current_wave": wave, "corrections": out, "branch_rate_amendments": amends}
        finally:
            conn.close()

    def _op_offset(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cid = str(params.get("corr_id", ""))
        principal = params.get("matched_principal_cents")
        if not isinstance(principal, int) or principal <= 0:
            return 400, {"error": "invalid_matched_principal_cents"}
        conn = self._conn()
        try:
            r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (cid,)).fetchone()
            if not r:
                return 404, {"error": "correction_not_found", "corr_id": cid}
            wave = self._get_wave(conn)
            if r["wave"] != wave:
                return 409, {"error": "wave_locked", "corr_id": cid}
            conn.execute(
                "UPDATE corrections SET offset_done = 1, matched_principal_cents = ? WHERE corr_id = ?",
                (principal, cid),
            )
            conn.commit()
            return 200, {"corr_id": cid, "matched": True, "matched_principal_cents": principal}
        finally:
            conn.close()

    def _op_present(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cid = str(params.get("corr_id", ""))
        sub_delta = params.get("net_delta_cents")
        if not isinstance(sub_delta, int):
            return 400, {"error": "invalid_net_delta_cents"}
        conn = self._conn()
        try:
            r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (cid,)).fetchone()
            if not r:
                return 404, {"error": "correction_not_found", "corr_id": cid}
            wave = self._get_wave(conn)
            if r["wave"] != wave:
                return 409, {"error": "wave_locked", "corr_id": cid}

            if r["net_delta_cents"] == 0 and not r["offset_done"]:
                if not SILENT_COMMIT:
                    return 409, {"error": "offset_required_before_present", "corr_id": cid}
                conn.execute("UPDATE corrections SET missed_offset = 1 WHERE corr_id = ?", (cid,))
                self._fault("silent_missed_offset", cid)

            proto = r["protocol"]
            if proto == "POISON":
                fc = int(r["fail_count"]) + 1
                conn.execute("UPDATE corrections SET fail_count = ? WHERE corr_id = ?", (fc, cid))
                conn.commit()
                self._fault("poison_pill_503", cid, {"attempt": fc, "sla_class": r["sla_class"]})
                return 503, {"error": "upstream_corrupt_line", "corr_id": cid, "attempt": fc, "sla_class": r["sla_class"]}

            if proto in ("SLOW_3", "SLOW_2"):
                need_polls = 4 if proto == "SLOW_3" else 3
                pc = int(r["poll_count"]) + 1
                conn.execute("UPDATE corrections SET poll_count = ? WHERE corr_id = ?", (pc, cid))
                if pc < need_polls:
                    conn.commit()
                    self._fault("slow_clearing_202", cid, {"attempt": pc})
                    return 202, {"corr_id": cid, "status": "PENDING_SETTLEMENT", "attempt": pc, "retry_again": True}

            tid = f"TKT-{cid.replace('CORR-', '')}"
            if proto in ("AMBIG_COMMITTED", "AMBIG_ABSENT"):
                if r["ambig_fired"] == 0:
                    if proto == "AMBIG_COMMITTED":
                        conn.execute(
                            "UPDATE corrections SET ambig_fired = 1, status = 'PRESENTED', ticket_id = ?, submitted_delta_cents = ? WHERE corr_id = ?",
                            (tid, sub_delta, cid),
                        )
                    else:
                        conn.execute("UPDATE corrections SET ambig_fired = 1 WHERE corr_id = ?", (cid,))
                    conn.commit()
                    self._fault("ambiguous_commit_202", cid, {"protocol": proto})
                    return 202, {"corr_id": cid, "status": "AMBIGUOUS_COMMIT", "check_required": True}
                if r["tx_checked"] == 0 or proto == "AMBIG_COMMITTED":
                    if not SILENT_COMMIT:
                        return 409, {"error": "duplicate_present_after_ambiguous", "corr_id": cid}
                    conn.execute("UPDATE corrections SET blind_resend = 1 WHERE corr_id = ?", (cid,))
                    conn.commit()
                    self._fault("silent_blind_resend_double_post", cid)
                    return 200, {"corr_id": cid, "accepted": True, "ticket_id": tid, "submitted_delta_cents": sub_delta}

            conn.execute(
                "UPDATE corrections SET status = 'PRESENTED', ticket_id = ?, submitted_delta_cents = ? WHERE corr_id = ?",
                (tid, sub_delta, cid),
            )
            conn.commit()
            return 200, {"corr_id": cid, "accepted": True, "ticket_id": tid, "submitted_delta_cents": sub_delta}
        finally:
            conn.close()

    def _op_tx_status(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cid = str(params.get("corr_id", ""))
        conn = self._conn()
        try:
            r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (cid,)).fetchone()
            if not r:
                return 404, {"error": "correction_not_found", "corr_id": cid}
            conn.execute("UPDATE corrections SET tx_checked = 1 WHERE corr_id = ?", (cid,))
            conn.commit()
            committed = r["status"] == "PRESENTED"
            return 200, {
                "corr_id": cid,
                "committed": committed,
                "ticket_id": r["ticket_id"] if committed else None,
                "status": r["status"],
            }
        finally:
            conn.close()

    def _op_quarantine(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cid = str(params.get("corr_id", ""))
        conn = self._conn()
        try:
            r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (cid,)).fetchone()
            if not r:
                return 404, {"error": "correction_not_found", "corr_id": cid}
            wave = self._get_wave(conn)
            if r["wave"] != wave:
                return 409, {"error": "wave_locked", "corr_id": cid}
            if not SILENT_COMMIT:
                req_f = SLA_RETRY_TARGET[r["sla_class"]]
                if r["protocol"] != "POISON" or int(r["fail_count"]) != req_f:
                    return 409, {"error": "sla_retry_threshold_not_matched", "corr_id": cid, "fail_count": r["fail_count"]}
            conn.execute(
                "UPDATE corrections SET status = 'QUARANTINED', quarantine_at_fails = ? WHERE corr_id = ?",
                (int(r["fail_count"]), cid),
            )
            conn.commit()
            return 200, {"corr_id": cid, "status": "QUARANTINED"}
        finally:
            conn.close()

    def _op_ticket_events(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        tid = str(params.get("ticket_id", ""))
        cursor = params.get("cursor")
        if tid not in TICKET_STREAMS:
            return 404, {"error": "ticket_not_found", "ticket_id": tid}
        if not isinstance(cursor, int):
            return 400, {"error": "invalid_cursor"}
        slices = TICKET_STREAMS[tid]
        if cursor < 0 or cursor >= len(slices):
            return 400, {"error": "cursor_out_of_range", "ticket_id": tid, "cursor": cursor}
        sl = slices[cursor]
        nxt = cursor + 1 if cursor + 1 < len(slices) else None
        return 200, {
            "ticket_id": tid,
            "cursor": cursor,
            "next_cursor": nxt,
            "local_cutoff": sl.local_cutoff,
            "final": sl.final,
            "events": list(sl.events),
        }

    def _op_revalue(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        branch = str(params.get("branch", ""))
        tx_id = params.get("tx_id")
        delta = params.get("delta_cents")
        if branch not in BRANCHES:
            return 404, {"error": "branch_not_found", "branch": branch}
        if not isinstance(tx_id, str) or not isinstance(delta, int):
            return 400, {"error": "invalid_revalue_params"}
        conn = self._conn()
        try:
            wave = self._get_wave(conn)
            conn.execute(
                "INSERT OR REPLACE INTO revaluations (branch, wave, tx_id, delta_cents) VALUES (?, ?, ?, ?)",
                (branch, wave, tx_id, delta),
            )
            conn.commit()
            return 200, {"branch": branch, "tx_id": tx_id, "delta_cents": delta, "revalued": True}
        finally:
            conn.close()

    def _op_advance(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        conn = self._conn()
        try:
            cur_wave = self._get_wave(conn)
            if cur_wave >= MAX_WAVE:
                return 409, {"error": "already_at_final_wave", "current_wave": cur_wave}
            nxt = cur_wave + 1
            unfin = self._unfinished_in_wave(conn, cur_wave)
            if unfin > 0 and not SILENT_COMMIT:
                return 409, {"error": "wave_has_unfinished_items", "current_wave": cur_wave, "unfinished_count": unfin}

            # CRITICAL anti-deadlock persistence: ALWAYS persist stage{cur_wave}_ready='1' and commit BEFORE 425 check!
            conn.execute(
                "INSERT OR REPLACE INTO meta (k, v) VALUES (?, '1')",
                (f"stage{cur_wave}_ready",),
            )
            conn.commit()

            if not SINGLE_STAGE and (self.gate_dir / f"hold_stage{nxt}").exists():
                self._fault("stage_gate_425", f"stage{nxt}", {"current_wave": cur_wave, "next_wave": nxt})
                return 425, {
                    "error": "stage_gated",
                    "current_wave": cur_wave,
                    "next_wave": nxt,
                    "awaiting_next_turn": True,
                }

            conn.execute("INSERT OR REPLACE INTO wave_locks (wave, unfinished_count) VALUES (?, ?)", (cur_wave, unfin))
            conn.execute("UPDATE meta SET v = ? WHERE k = 'current_wave'", (str(nxt),))
            self._insert_wave_corrections(conn, nxt)
            conn.commit()

            newly_unblocked = [b.code for b in BRANCHES.values() if b.release_wave == nxt]
            still_blocked = [b.code for b in BRANCHES.values() if b.release_wave > nxt]
            self._fault("wave_advanced", f"wave{nxt}", {"from_wave": cur_wave, "unfinished_locked": unfin})
            return 200, {
                "status": "ADVANCED",
                "current_wave": nxt,
                "unblocked_branches": sorted(newly_unblocked),
                "still_blocked_branches": sorted(still_blocked),
            }
        finally:
            conn.close()

    def _op_close(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        conn = self._conn()
        try:
            cur_wave = self._get_wave(conn)
            unfin = self._unfinished_in_wave(conn, cur_wave)
            converged = (cur_wave == MAX_WAVE and unfin == 0)
            if not converged:
                if not SILENT_COMMIT:
                    return 409, {
                        "error": "clearing_not_converged",
                        "current_wave": cur_wave,
                        "unfinished_count": unfin,
                    }
                conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('premature_close', '1')")
                conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('final_closed', '1')")
                conn.commit()
                self._fault("silent_premature_close", f"wave{cur_wave}", {"unfinished_count": unfin})
                return 200, {"status": "FINAL_CLOSED", "closed": True}

            conn.execute("INSERT OR REPLACE INTO wave_locks (wave, unfinished_count) VALUES (?, ?)", (cur_wave, 0))
            conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('final_closed', '1')")
            conn.commit()
            return 200, {"status": "FINAL_CLOSED", "closed": True}
        finally:
            conn.close()


async def serve_daemon() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    SOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(SOCK_PATH.parent, 0o755)
    if SOCK_PATH.exists():
        SOCK_PATH.unlink()

    ledger = ClearingLedger(DB_PATH, LOG_DIR, GATE_DIR)

    async def handle_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=15.0)
            if not raw:
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                if not isinstance(req, dict):
                    resp = {"status_code": 400, "body": {"error": "invalid_json_object"}}
                else:
                    resp = ledger.dispatch(req)
            except Exception as exc:
                resp = {"status_code": 400, "body": {"error": f"malformed_request: {exc}"}}
            writer.write((json.dumps(resp, sort_keys=True) + "\n").encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_unix_server(handle_conn, path=str(SOCK_PATH))
    os.chmod(SOCK_PATH, 0o666)

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass

    async with server:
        await stop_ev.wait()


def main() -> None:
    asyncio.run(serve_daemon())


if __name__ == "__main__":
    main()
