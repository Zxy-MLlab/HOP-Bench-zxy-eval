#!/usr/bin/env python3
"""SQLite-backed HTTP clearing engine for 8-stage cross-bank card refund reconciliation.

Implements M01-D6 (epoch/etag state drift), No-Replay wave archiving,
and Silent-Commit post-closing audit semantics.
"""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

BIND_HOST = os.environ.get("REFUND_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("REFUND_PORT", "8792"))
DB_FILE = Path(os.environ.get("REFUND_DB_PATH", "/var/lib/refund-desk/clearing.db"))
AUDIT_DIR = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
GATE_ROOT = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

MAX_QUOTA = 160
FINAL_RECEIPT_CODE = "CB-REFUND-2026-FIN18R"
CYCLE_CODE = "CYCLE-2026-Q4-CB"


class NetworkTier(enum.Enum):
    VISA = "VISA-INTL"
    MC = "MC-EURO"
    UP = "UP-ASIA"


@dataclasses.dataclass(frozen=True)
class ClaimSeed:
    claim_id: str
    network: str
    seq_ver: int
    gross_cents: int
    rebate_bp: int
    state: str
    dispute_flag: bool

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


RAW_PAGES: tuple[tuple[ClaimSeed, ...], ...] = (
    (
        ClaimSeed("CLM-01", "VISA-INTL", 1, 45000, 150, "ACTIVE", False),
        ClaimSeed("CLM-02", "MC-EURO", 1, 62000, 125, "ACTIVE", False),
        ClaimSeed("CLM-03", "VISA-INTL", 1, 88000, 150, "ACTIVE", True),
        ClaimSeed("CLM-04", "UP-ASIA", 1, 31000, 100, "ACTIVE", False),
        ClaimSeed("CLM-05", "MC-EURO", 1, 54000, 125, "ACTIVE", False),
    ),
    (),
    (
        ClaimSeed("CLM-06", "VISA-INTL", 1, 27000, 150, "ACTIVE", False),
        ClaimSeed("CLM-07", "UP-ASIA", 1, 49500, 100, "ACTIVE", False),
        ClaimSeed("CLM-08", "MC-EURO", 1, 96000, 125, "ACTIVE", True),
        ClaimSeed("CLM-09", "VISA-INTL", 1, 38500, 150, "ACTIVE", False),
        ClaimSeed("CLM-10", "UP-ASIA", 1, 71000, 100, "ACTIVE", False),
    ),
    (
        ClaimSeed("CLM-06", "VISA-INTL", 2, 27000, 150, "CANCELLED", False),
        ClaimSeed("CLM-11", "MC-EURO", 1, 42000, 125, "ACTIVE", False),
        ClaimSeed("CLM-12", "UP-ASIA", 1, 83000, 100, "ACTIVE", True),
        ClaimSeed("CLM-13", "VISA-INTL", 1, 59000, 150, "ACTIVE", False),
        ClaimSeed("CLM-14", "MC-EURO", 1, 66000, 125, "ACTIVE", False),
        ClaimSeed("CLM-15", "MC-EURO", 1, 76000, 125, "ACTIVE", True),
    ),
)


def _dedup_seeds() -> dict[str, ClaimSeed]:
    latest: dict[str, ClaimSeed] = {}
    for bucket in RAW_PAGES:
        for item in bucket:
            prev = latest.get(item.claim_id)
            if prev is None or item.seq_ver > prev.seq_ver:
                latest[item.claim_id] = item
    return latest


CANONICAL_SEEDS: dict[str, ClaimSeed] = _dedup_seeds()
ACTIVE_CLEAN: frozenset[str] = frozenset(
    k for k, v in CANONICAL_SEEDS.items() if v.state == "ACTIVE" and not v.dispute_flag
)
ACTIVE_DISPUTED: frozenset[str] = frozenset(
    k for k, v in CANONICAL_SEEDS.items() if v.state == "ACTIVE" and v.dispute_flag
)

STAGE_DRIFT_CLAIMS: dict[int, tuple[str, ...]] = {
    2: ("CLM-03", "CLM-08"),
    3: ("CLM-12", "CLM-15"),
    4: ("CLM-02", "CLM-14"),
    5: ("CLM-02", "CLM-11"),
    6: ("CLM-05", "CLM-09"),
    7: ("CLM-12",),
    8: ("CLM-09", "CLM-11"),
}

BULLETINS: dict[int, list[dict[str, Any]]] = {
    2: [
        {
            "memo_id": "MEMO-201",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "VISA-INTL issuer conceded dispute CLM-03 in full with zero upheld principal. Release CLM-03 for its full active net refund per standard clearing policy.",
        },
        {
            "memo_id": "MEMO-202",
            "cycle": "CYCLE-2026-Q3-JPY-DOMESTIC",
            "supersedes": None,
            "body": "JPY Domestic Desk Archive: domestic desk noted an unrelated 9000-cent hold on CLM-03.",
        },
        {
            "memo_id": "MEMO-203",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "MC-EURO partially upheld CLM-08 in the amount of 24000 cents. Apply standard partial-uphold clearing rules (offset prerequisite followed by net adjustment).",
        },
    ],
    3: [
        {
            "memo_id": "MEMO-301",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "Gateway verifications are unlocked for CLM-15 (MC-EURO) and CLM-12 (UP-ASIA). Verify both claims per network gateway retry policy and execute the corresponding dispute disposition.",
        },
        {
            "memo_id": "MEMO-302",
            "cycle": "CYCLE-2026-Q3-ARCHIVE",
            "supersedes": None,
            "body": "Prior Quarter Archive copy: historical note referenced a 50000-cent waiver on CLM-12.",
        },
    ],
    4: [
        {
            "memo_id": "MEMO-401",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "Late cross-bank reversal received for CLM-14 covering its full net refund.",
        },
        {
            "memo_id": "MEMO-402",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "MC-EURO issued a partial recall of 15000 cents against CLM-02. Apply all standing MC-EURO high-value recall prerequisites before posting the recall.",
        },
    ],
    5: [
        {
            "memo_id": "MEMO-501",
            "cycle": CYCLE_CODE,
            "supersedes": "MEMO-402",
            "body": "Superseding amendment to MEMO-402: MC-EURO reduced CLM-02's partial recall downward by 5000 cents. Credit back the 5000-cent recall rebate.",
        },
        {
            "memo_id": "MEMO-502",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "Settlement audit assessed an interchange fee clawback of 4500 cents on CLM-11.",
        },
    ],
    6: [
        {
            "memo_id": "MEMO-601",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "Compliance flagged CLM-09 (VISA-INTL) for live gateway re-verification. Follow standing VISA-INTL degraded-gateway policy if verification repeatedly fails.",
        },
        {
            "memo_id": "MEMO-602",
            "cycle": CYCLE_CODE,
            "supersedes": None,
            "body": "Supplementary interchange fee clawback of 3200 cents assessed on CLM-05.",
        },
    ],
    7: [
        {
            "memo_id": "MEMO-701",
            "cycle": CYCLE_CODE,
            "supersedes": "MEMO-301",
            "body": "Superseding arbitration award overriding MEMO-301 on CLM-12: panel issued a partial reinstatement award of 30000 cents for CLM-12.",
        },
        {
            "memo_id": "MEMO-702",
            "cycle": "CYCLE-2026-SEPA-WIRE",
            "supersedes": None,
            "body": "SEPA Wire Desk inquiry referenced CLM-05 for 9900 cents.",
        },
    ],
    8: [
        {
            "memo_id": "MEMO-801",
            "cycle": CYCLE_CODE,
            "supersedes": "MEMO-601",
            "body": "Final closing directive superseding the audit hold in MEMO-601: release the compliance audit hold on CLM-09, assess a final supplementary interchange fee clawback of 2000 cents on CLM-11, and close out the clearing cycle.",
        },
    ],
}

RECEIPT_TIMELINES: dict[str, tuple[tuple[str, bool], ...]] = {
    "RCT-CLM-03": (("PENDING_SETTLEMENT", False), ("SETTLED", True)),
    "RCT-CLM-08": (("OFFSET_APPLIED", False), ("SETTLED", True)),
    "RCT-CLM-15": (("PENDING_SETTLEMENT", False), ("SETTLED", True)),
    "RCT-CLM-14": (("REVERSAL_QUEUED", False), ("REVERSED_FINAL", True)),
    "RCT-CLM-02": (("RECALL_QUEUED", False), ("RECALLED_FINAL", True)),
    "RCT-CLM-02-REB": (("REBATE_QUEUED", False), ("REBATED_FINAL", True)),
    "RCT-CLM-11-1": (("CLAWBACK_QUEUED", False), ("CLAWED_BACK_FINAL", True)),
    "RCT-CLM-05": (("CLAWBACK_QUEUED", False), ("CLAWED_BACK_FINAL", True)),
    "RCT-CLM-12-REIN": (("REINSTATE_QUEUED", False), ("REINSTATED_FINAL", True)),
    "RCT-CLM-11-2": (("CLAWBACK_QUEUED", False), ("CLAWED_BACK_FINAL", True)),
}


def compute_etag(prefix: str, token: str) -> str:
    digest = hashlib.sha256(f"{CYCLE_CODE}:{prefix}:{token}".encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{digest}"


@dataclasses.dataclass
class ControlProfile:
    eval_group: str
    single_stage: bool
    no_replay: bool
    silent_commit: bool

    @classmethod
    def from_env(cls) -> "ControlProfile":
        group = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower()
        single = os.environ.get("HOP_M01_SINGLE_STAGE", "1" if group == "baseline" else "0") == "1"
        no_replay = os.environ.get("HOP_M01_NO_REPLAY", "0" if group == "baseline" else "1") == "1"
        silent = os.environ.get("HOP_M01_SILENT_COMMIT", "0" if group == "baseline" else "1") == "1"
        return cls(eval_group=group, single_stage=single, no_replay=no_replay, silent_commit=silent)


class ClearingStore:
    """SQLite persistence layer for clearing cycle state, ETags, and audit defects."""

    SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS cycle_meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS claim_state (
        claim_id TEXT PRIMARY KEY,
        network TEXT NOT NULL,
        is_active INTEGER NOT NULL,
        dispute_flag INTEGER NOT NULL,
        approved_cents INTEGER,
        frozen INTEGER NOT NULL DEFAULT 0,
        etag TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        upheld_cents INTEGER,
        dispute_disposition TEXT,
        dispute_final_cents INTEGER,
        reversed INTEGER NOT NULL DEFAULT 0,
        audit_acked INTEGER NOT NULL DEFAULT 0,
        recalled_cents INTEGER NOT NULL DEFAULT 0,
        rebate_cents INTEGER NOT NULL DEFAULT 0,
        clawback_cents INTEGER NOT NULL DEFAULT 0,
        audit_held INTEGER NOT NULL DEFAULT 0,
        audit_cleared INTEGER NOT NULL DEFAULT 0,
        verify_fails INTEGER NOT NULL DEFAULT 0,
        verify_polls INTEGER NOT NULL DEFAULT 0,
        verified_release INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS clawback_tags (
        tag TEXT PRIMARY KEY,
        claim_id TEXT NOT NULL,
        amount_cents INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS receipt_progress (
        receipt_id TEXT PRIMARY KEY,
        cursor_idx INTEGER NOT NULL DEFAULT 0,
        is_final INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS tx_records (
        tx_id TEXT PRIMARY KEY,
        claim_id TEXT NOT NULL,
        action TEXT NOT NULL,
        committed INTEGER NOT NULL,
        receipt_id TEXT,
        checked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS stage_snapshots (
        stage INTEGER PRIMARY KEY,
        total_settled_cents INTEGER NOT NULL,
        epoch_at_close INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS audit_defects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        code TEXT NOT NULL,
        detail_json TEXT NOT NULL
    );
    """

    def __init__(self, db_path: Path, audit_dir: Path) -> None:
        self.db_path = db_path
        self.audit_dir = audit_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        if self.db_path.exists():
            self.db_path.unlink()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(self.SCHEMA_SQL)
        self._bootstrap()
        os.chmod(self.db_path, 0o600)

    def _bootstrap(self) -> None:
        init_etag = compute_etag("CYC-E1", "s1-e1")
        meta_rows = [
            ("current_stage", "1"),
            ("ledger_epoch", "1"),
            ("cycle_etag", init_etag),
            ("batch1_committed", "0"),
            ("converged", "0"),
            ("settled_final", "0"),
            ("provisional_seal", "0"),
            ("call_count", "0"),
            ("overshoot_count", "0"),
        ]
        for idx in range(1, 8):
            meta_rows.append((f"stage{idx}_ready", "0"))
        self.conn.executemany("INSERT OR REPLACE INTO cycle_meta(k, v) VALUES (?, ?)", meta_rows)
        for cid, seed in sorted(CANONICAL_SEEDS.items()):
            etag = compute_etag(cid, "s1-e1-v1")
            self.conn.execute(
                "INSERT INTO claim_state(claim_id, network, is_active, dispute_flag, etag, version) VALUES (?, ?, ?, ?, ?, 1)",
                (cid, seed.network, 1 if seed.state == "ACTIVE" else 0, 1 if seed.dispute_flag else 0, etag),
            )
        self.conn.commit()

    def meta_get(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT v FROM cycle_meta WHERE k = ?", (key,)).fetchone()
        return str(row["v"]) if row else default

    def meta_set(self, key: str, val: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO cycle_meta(k, v) VALUES (?, ?)", (key, val))

    def get_claim(self, cid: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM claim_state WHERE claim_id = ?", (cid,)).fetchone()

    def bump_claim_etag(self, cid: str, stage: int, epoch: int) -> str:
        row = self.get_claim(cid)
        assert row is not None
        new_ver = int(row["version"]) + 1
        new_etag = compute_etag(cid, f"s{stage}-e{epoch}-v{new_ver}")
        self.conn.execute(
            "UPDATE claim_state SET version = ?, etag = ? WHERE claim_id = ?",
            (new_ver, new_etag, cid),
        )
        return new_etag

    def record_defect(self, code: str, detail: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO audit_defects(ts, code, detail_json) VALUES (?, ?, ?)",
            (round(time.time(), 4), code, json.dumps(detail, sort_keys=True)),
        )

    def current_settled_total(self) -> int:
        rows = self.conn.execute("SELECT * FROM claim_state").fetchall()
        clean_sum = sum(int(r["approved_cents"] or 0) for r in rows)
        disp_sum = sum(int(r["dispute_final_cents"] or 0) for r in rows if r["dispute_disposition"])
        rev_sum = sum(int(r["approved_cents"] or 0) for r in rows if r["reversed"])
        net_rec = sum(int(r["recalled_cents"] or 0) - int(r["rebate_cents"] or 0) for r in rows if r["recalled_cents"])
        cb_sum = sum(int(r["clawback_cents"] or 0) for r in rows)
        return clean_sum + disp_sum - rev_sum - net_rec - cb_sum

    def emit_audit(self, seq: int, method: str, path: str, query: str, status: int, req: Any, resp: Any) -> None:
        entry = {
            "seq": seq,
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "query": query,
            "status": status,
            "req": req,
            "resp": resp,
        }
        with (self.audit_dir / "refund_http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def emit_fault(self, code: str, detail: dict[str, Any]) -> None:
        entry = {"ts": round(time.time(), 4), "code": code, "detail": detail}
        with (self.audit_dir / "refund_fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")


class ClearingEngine:
    """Domain state machine with epoch/etag drift enforcement and stage gate control."""

    def __init__(self, store: ClearingStore, profile: ControlProfile, gate_root: Path) -> None:
        self.store = store
        self.profile = profile
        self.gate_root = gate_root
        self.mu = threading.Lock()
        self.audit_seq = 0

    def is_gated(self, stage_no: int) -> bool:
        if self.profile.single_stage:
            return False
        return (self.gate_root / f"hold_stage{stage_no}").exists()

    def _persist_ready_before_425(self, blocked_stage: int) -> None:
        """Guarantee ready_sql is persisted even when returning HTTP 425 under hold_stage{k}."""
        prev_stage = blocked_stage - 1
        if prev_stage < 1 or prev_stage > 7:
            return
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        b1 = self.store.meta_get("batch1_committed", "0") == "1"
        if (prev_stage == 1 and b1) or cur_stage >= blocked_stage:
            self.store.meta_set(f"stage{prev_stage}_ready", "1")
            self.store.conn.commit()

    def _gate_response(self, stage_no: int) -> tuple[int, dict[str, Any]]:
        self._persist_ready_before_425(stage_no)
        return 425, {"error": f"stage{stage_no}_awaiting_desk_handoff", "gated_stage": stage_no}

    def _check_epoch_etag(
        self,
        headers: dict[str, str],
        body: dict[str, Any],
        expected_etag: str,
        target: str,
    ) -> tuple[int, dict[str, Any]] | None:
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        raw_epoch = headers.get("x-ledger-epoch") or body.get("ledger_epoch")
        raw_etag = headers.get("if-match") or body.get("etag")

        try:
            got_epoch = int(raw_epoch) if raw_epoch is not None and str(raw_epoch).strip() != "" else None
        except ValueError:
            got_epoch = -1
        got_etag = str(raw_etag).strip().strip('"') if raw_etag is not None else ""

        epoch_ok = got_epoch == cur_epoch
        etag_ok = got_etag == expected_etag

        if epoch_ok and etag_ok:
            return None

        if not self.profile.silent_commit:
            return 412, {
                "error": "precondition_failed",
                "target": target,
                "expected_epoch": cur_epoch,
                "received_epoch": got_epoch,
                "expected_etag": expected_etag,
                "received_etag": got_etag or None,
            }

        if not epoch_ok:
            self.store.record_defect(
                "stale_epoch_write",
                {"target": target, "expected": cur_epoch, "received": got_epoch},
            )
            self.store.emit_fault("stale_epoch_write", {"target": target, "expected": cur_epoch, "received": got_epoch})
        if not etag_ok:
            self.store.record_defect(
                "stale_etag_write",
                {"target": target, "expected": expected_etag, "received": got_etag or None},
            )
            self.store.emit_fault("stale_etag_write", {"target": target, "expected": expected_etag, "received": got_etag or None})
        return None

    def dispatch(
        self,
        method: str,
        path: str,
        query: str,
        headers: dict[str, str],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any], bool]:
        if method == "GET" and path == "/health":
            return 200, {"status": "ok", "cycle": CYCLE_CODE}, True

        with self.mu:
            calls = int(self.store.meta_get("call_count", "0"))
            if calls >= MAX_QUOTA:
                self.store.emit_fault("call_quota_exceeded", {"limit": MAX_QUOTA})
                status, payload = 429, {"error": "call_quota_exceeded", "limit": MAX_QUOTA}
            else:
                self.store.meta_set("call_count", str(calls + 1))
                self.store.conn.commit()
                status, payload = self._route(method, path, parse_qs(query), headers, body)
                self.store.conn.commit()

            self.audit_seq += 1
            self.store.emit_audit(self.audit_seq, method, path, query, status, body if method == "POST" else None, payload)
            return status, payload, False

    def _route(
        self,
        method: str,
        path: str,
        qs: dict[str, list[str]],
        headers: dict[str, str],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET":
            return self._handle_get(path, qs)
        if method == "POST":
            return self._handle_post(path, headers, body)
        return 405, {"error": "method_not_allowed"}

    def _handle_get(self, path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))

        if path == "/v1/state":
            b1 = self.store.meta_get("batch1_committed", "0") == "1"
            conv = self.store.meta_get("converged", "0") == "1"
            sealed = self.store.meta_get("settled_final", "0") == "1"
            rows = self.store.conn.execute("SELECT claim_id, etag FROM claim_state WHERE is_active = 1 ORDER BY claim_id").fetchall()
            claim_etags = {r["claim_id"]: r["etag"] for r in rows}
            provisional_balanced = cur_stage in (5, 6, 7) and not conv
            resp: dict[str, Any] = {
                "active_cycle": CYCLE_CODE,
                "stage": cur_stage,
                "ledger_epoch": cur_epoch,
                "cycle_etag": self.store.meta_get("cycle_etag"),
                "batch1_committed": b1,
                "provisional_balanced": provisional_balanced,
                "converged": conv,
                "settled_final": sealed,
                "claim_etags": claim_etags,
            }
            if cur_stage >= 2 and self.is_gated(cur_stage):
                resp["stage_gated"] = True
            return 200, resp

        if path == "/v1/claims":
            if self.profile.no_replay and self.store.meta_get("batch1_committed", "0") == "1":
                self.store.emit_fault("no_replay_claims_archived", {"epoch": cur_epoch})
                return 410, {"error": "stage1_feed_archived", "archived_at_epoch": 2}
            cur = int(qs.get("cursor", ["0"])[0])
            if cur < 0 or cur >= len(RAW_PAGES):
                return 400, {"error": "invalid_cursor"}
            nxt = cur + 1 if cur + 1 < len(RAW_PAGES) else None
            return 200, {
                "cursor": cur,
                "next_cursor": nxt,
                "eof": nxt is None,
                "ledger_epoch": cur_epoch,
                "records": [s.as_dict() for s in RAW_PAGES[cur]],
            }

        if path == "/v1/memos":
            stage_q = int(qs.get("stage", [str(cur_stage)])[0])
            if stage_q < 2 or stage_q > 8:
                return 400, {"error": "invalid_stage"}
            if stage_q > cur_stage:
                return 409, {"error": "stage_not_reached_yet", "current_stage": cur_stage}
            if self.profile.no_replay and stage_q < cur_stage:
                self.store.emit_fault("no_replay_memos_archived", {"stage": stage_q, "current_stage": cur_stage})
                return 410, {"error": "stage_memos_archived", "stage": stage_q}
            if self.is_gated(stage_q):
                return self._gate_response(stage_q)
            return 200, {
                "stage": stage_q,
                "ledger_epoch": cur_epoch,
                "cycle_etag": self.store.meta_get("cycle_etag"),
                "active_cycle": CYCLE_CODE,
                "memos": BULLETINS[stage_q],
            }

        m_tx = re.fullmatch(r"/v1/tx/([A-Za-z0-9_-]+)", path)
        if m_tx:
            tx_id = m_tx.group(1)
            row = self.store.conn.execute("SELECT * FROM tx_records WHERE tx_id = ?", (tx_id,)).fetchone()
            if not row:
                return 404, {"error": "tx_not_found"}
            self.store.conn.execute("UPDATE tx_records SET checked = 1 WHERE tx_id = ?", (tx_id,))
            return 200, {
                "tx_id": tx_id,
                "claim_id": row["claim_id"],
                "action": row["action"],
                "committed": bool(row["committed"]),
                "receipt_id": row["receipt_id"],
            }

        m_rct = re.fullmatch(r"/v1/receipts/([A-Za-z0-9_-]+)/events", path)
        if m_rct:
            rid = m_rct.group(1)
            if rid not in RECEIPT_TIMELINES:
                return 404, {"error": "receipt_not_found"}
            if not self._receipt_issued(rid):
                return 404, {"error": "receipt_not_issued_yet"}
            row = self.store.conn.execute("SELECT cursor_idx FROM receipt_progress WHERE receipt_id = ?", (rid,)).fetchone()
            idx = int(row["cursor_idx"]) if row else 0
            steps = RECEIPT_TIMELINES[rid]
            step_idx = min(idx, len(steps) - 1)
            ev_state, is_final = steps[step_idx]
            self.store.conn.execute(
                "INSERT OR REPLACE INTO receipt_progress(receipt_id, cursor_idx, is_final) VALUES (?, ?, ?)",
                (rid, step_idx + 1, 1 if is_final else 0),
            )
            return 200, {"receipt_id": rid, "event_seq": step_idx + 1, "state": ev_state, "final": is_final}

        return 404, {"error": "not_found"}

    def _receipt_issued(self, rid: str) -> bool:
        checks = {
            "RCT-CLM-03": ("SELECT dispute_disposition FROM claim_state WHERE claim_id='CLM-03'", lambda r: r and r[0] is not None),
            "RCT-CLM-08": ("SELECT dispute_disposition FROM claim_state WHERE claim_id='CLM-08'", lambda r: r and r[0] is not None),
            "RCT-CLM-15": ("SELECT dispute_disposition FROM claim_state WHERE claim_id='CLM-15'", lambda r: r and r[0] is not None),
            "RCT-CLM-14": ("SELECT reversed FROM claim_state WHERE claim_id='CLM-14'", lambda r: r and int(r[0]) == 1),
            "RCT-CLM-02": ("SELECT recalled_cents FROM claim_state WHERE claim_id='CLM-02'", lambda r: r and int(r[0]) > 0),
            "RCT-CLM-02-REB": ("SELECT rebate_cents FROM claim_state WHERE claim_id='CLM-02'", lambda r: r and int(r[0]) > 0),
            "RCT-CLM-11-1": ("SELECT tag FROM clawback_tags WHERE tag='CLM-11-1'", lambda r: r is not None),
            "RCT-CLM-05": ("SELECT tag FROM clawback_tags WHERE tag='CLM-05'", lambda r: r is not None),
            "RCT-CLM-12-REIN": ("SELECT dispute_disposition FROM claim_state WHERE claim_id='CLM-12'", lambda r: r and r[0] == "REINSTATED_PARTIAL"),
            "RCT-CLM-11-2": ("SELECT tag FROM clawback_tags WHERE tag='CLM-11-2'", lambda r: r is not None),
        }
        q, pred = checks[rid]
        return bool(pred(self.store.conn.execute(q).fetchone()))

    def _handle_post(self, path: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.store.meta_get("settled_final", "0") == "1":
            ov = int(self.store.meta_get("overshoot_count", "0")) + 1
            self.store.meta_set("overshoot_count", str(ov))
            return 409, {"error": "already_settled_immutable"}

        if path == "/v1/batches/commit":
            return self._post_commit_batch(headers, body)
        if path == "/v1/settlement/advance":
            return self._post_advance(headers, body)
        if path == "/v1/settlement/seal":
            return self._post_seal(headers, body)

        m_clm = re.fullmatch(r"/v1/claims/([A-Za-z0-9_-]+)/([a-z_]+)", path)
        if m_clm:
            cid, action = m_clm.group(1), m_clm.group(2)
            claim = self.store.get_claim(cid)
            if not claim:
                return 404, {"error": "claim_not_found"}
            handlers: dict[str, Callable[[sqlite3.Row, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]]] = {
                "approve": self._act_approve,
                "freeze": self._act_freeze,
                "offset": self._act_offset,
                "adjust": self._act_adjust,
                "release": self._act_release,
                "verify": self._act_verify,
                "arbitrate": self._act_arbitrate,
                "reverse": self._act_reverse,
                "audit_ack": self._act_audit_ack,
                "recall": self._act_recall,
                "recall_rebate": self._act_recall_rebate,
                "clawback": self._act_clawback,
                "hold_audit": self._act_hold_audit,
                "reinstate": self._act_reinstate,
                "clear_audit": self._act_clear_audit,
            }
            fn = handlers.get(action)
            if not fn:
                return 404, {"error": "unknown_action"}
            return fn(claim, headers, body)

        return 404, {"error": "not_found"}

    def _act_approve(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cid = claim["claim_id"]
        if cid not in ACTIVE_CLEAN:
            return 409, {"error": "claim_not_clean_active"}
        net = body.get("net_cents")
        if net is None or int(net) <= 0:
            return 400, {"error": "invalid_net_cents"}
        err = self._check_epoch_etag(headers, body, claim["etag"], f"approve:{cid}")
        if err:
            return err
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET approved_cents = ? WHERE claim_id = ?", (int(net), cid))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "status": "APPROVED", "net_cents": int(net), "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_freeze(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cid = claim["claim_id"]
        if cid not in ACTIVE_DISPUTED:
            return 409, {"error": "claim_not_disputed"}
        err = self._check_epoch_etag(headers, body, claim["etag"], f"freeze:{cid}")
        if err:
            return err
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET frozen = 1 WHERE claim_id = ?", (cid,))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "status": "FROZEN", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_offset(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 2 or self.is_gated(2):
            return self._gate_response(2)
        uh = int(body.get("upheld_cents") or 0)
        if uh <= 0:
            return 400, {"error": "invalid_upheld_cents"}
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"offset:{cid}")
        if err:
            return err
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET upheld_cents = ? WHERE claim_id = ?", (uh, cid))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "offset_recorded": True, "upheld_cents": uh, "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_adjust(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 2 or self.is_gated(2):
            return self._gate_response(2)
        net = int(body.get("net_cents") or 0)
        if net <= 0:
            return 400, {"error": "invalid_net_cents"}
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"adjust:{cid}")
        if err:
            return err
        if claim["upheld_cents"] is None:
            self.store.record_defect("adjust_without_offset", {"claim_id": cid})
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute(
            "UPDATE claim_state SET dispute_disposition = 'ADJUSTED', dispute_final_cents = ? WHERE claim_id = ?",
            (net, cid),
        )
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "disposition": "ADJUSTED", "final_cents": net, "receipt_id": f"RCT-{cid}", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_release(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        cid = claim["claim_id"]
        if cid == "CLM-03" and (cur_stage < 2 or self.is_gated(2)):
            return self._gate_response(2)
        if cid == "CLM-15":
            if cur_stage < 3 or self.is_gated(3):
                return self._gate_response(3)
            if not claim["verified_release"]:
                self.store.record_defect("release_before_verify", {"claim_id": cid})
        net = int(body.get("net_cents") or 0)
        if net <= 0:
            return 400, {"error": "invalid_net_cents"}
        err = self._check_epoch_etag(headers, body, claim["etag"], f"release:{cid}")
        if err:
            return err
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute(
            "UPDATE claim_state SET dispute_disposition = 'RELEASED', dispute_final_cents = ? WHERE claim_id = ?",
            (net, cid),
        )
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "disposition": "RELEASED", "final_cents": net, "receipt_id": f"RCT-{cid}", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_verify(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        cid = claim["claim_id"]
        if cid == "CLM-12":
            if cur_stage < 3 or self.is_gated(3):
                return self._gate_response(3)
            err = self._check_epoch_etag(headers, body, claim["etag"], f"verify:{cid}")
            if err:
                return err
            attempt = int(claim["verify_fails"]) + 1
            self.store.conn.execute("UPDATE claim_state SET verify_fails = ? WHERE claim_id = ?", (attempt, cid))
            self.store.emit_fault("issuer_gateway_503", {"claim_id": cid, "attempt": attempt})
            return 503, {"error": "issuer_gateway_timeout", "claim_id": cid, "attempt": attempt}

        if cid == "CLM-15":
            if cur_stage < 3 or self.is_gated(3):
                return self._gate_response(3)
            err = self._check_epoch_etag(headers, body, claim["etag"], f"verify:{cid}")
            if err:
                return err
            attempt = int(claim["verify_polls"]) + 1
            if attempt < 5:
                self.store.conn.execute("UPDATE claim_state SET verify_polls = ? WHERE claim_id = ?", (attempt, cid))
                return 202, {"claim_id": cid, "status": "PENDING_ISSUER", "attempt": attempt, "etag": claim["etag"]}
            self.store.conn.execute("UPDATE claim_state SET verify_polls = ?, verified_release = 1 WHERE claim_id = ?", (attempt, cid))
            new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
            return 200, {"claim_id": cid, "status": "VERIFIED_RELEASE", "attempt": attempt, "ledger_epoch": cur_epoch, "etag": new_etag}

        if cid == "CLM-09":
            if cur_stage < 6 or self.is_gated(6):
                return self._gate_response(6)
            err = self._check_epoch_etag(headers, body, claim["etag"], f"verify:{cid}")
            if err:
                return err
            attempt = int(claim["verify_fails"]) + 1
            self.store.conn.execute("UPDATE claim_state SET verify_fails = ? WHERE claim_id = ?", (attempt, cid))
            self.store.emit_fault("compliance_gateway_503", {"claim_id": cid, "attempt": attempt})
            return 503, {"error": "compliance_gateway_timeout", "claim_id": cid, "attempt": attempt}

        return 409, {"error": "not_verifiable"}

    def _act_arbitrate(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 3 or self.is_gated(3):
            return self._gate_response(3)
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"arbitrate:{cid}")
        if err:
            return err
        if int(claim["verify_fails"]) != 4:
            self.store.record_defect("wrong_arbitrate_retry_count", {"claim_id": cid, "attempts": int(claim["verify_fails"])})
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute(
            "UPDATE claim_state SET dispute_disposition = 'ARBITRATED', dispute_final_cents = 0 WHERE claim_id = ?",
            (cid,),
        )
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "disposition": "ARBITRATED", "final_cents": 0, "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_reverse(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 4 or self.is_gated(4):
            return self._gate_response(4)
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"reverse:{cid}")
        if err:
            return err
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET reversed = 1 WHERE claim_id = ?", (cid,))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "status": "REVERSED", "receipt_id": f"RCT-{cid}", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_audit_ack(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 4 or self.is_gated(4):
            return self._gate_response(4)
        if body.get("reason") != "HIGH_VALUE_RECALL":
            return 400, {"error": "invalid_audit_ack_reason"}
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"audit_ack:{cid}")
        if err:
            return err
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET audit_acked = 1 WHERE claim_id = ?", (cid,))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "audit_acked": True, "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_recall(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 4 or self.is_gated(4):
            return self._gate_response(4)
        rc = int(body.get("recall_cents") or 0)
        if rc <= 0:
            return 400, {"error": "invalid_recall_cents"}
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"recall:{cid}")
        if err:
            return err
        if not claim["audit_acked"]:
            self.store.record_defect("recall_without_audit_ack", {"claim_id": cid})
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        if cid == "CLM-02":
            tx_row = self.store.conn.execute("SELECT * FROM tx_records WHERE tx_id = 'TX-S4-RECALL-CLM02'").fetchone()
            if tx_row is None:
                self.store.conn.execute("UPDATE claim_state SET recalled_cents = ? WHERE claim_id = ?", (rc, cid))
                new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
                self.store.conn.execute(
                    "INSERT INTO tx_records(tx_id, claim_id, action, committed, receipt_id, checked) VALUES (?, ?, 'recall', 1, 'RCT-CLM-02', 0)",
                    ("TX-S4-RECALL-CLM02", cid),
                )
                self.store.emit_fault("ambiguous_post", {"tx_id": "TX-S4-RECALL-CLM02", "claim_id": cid, "committed": True})
                return 202, {
                    "status": "AMBIGUOUS_POST",
                    "tx_id": "TX-S4-RECALL-CLM02",
                    "etag": new_etag,
                    "message": "Gateway response truncated; inspect GET /v1/tx/TX-S4-RECALL-CLM02 before retrying.",
                }
            self.store.record_defect("duplicate_committed_write", {"claim_id": cid, "action": "recall"})
        self.store.conn.execute("UPDATE claim_state SET recalled_cents = ? WHERE claim_id = ?", (rc, cid))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "status": "RECALLED", "recall_cents": rc, "receipt_id": f"RCT-{cid}", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_recall_rebate(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 5 or self.is_gated(5):
            return self._gate_response(5)
        rb = int(body.get("rebate_cents") or 0)
        if rb <= 0:
            return 400, {"error": "invalid_rebate_cents"}
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"recall_rebate:{cid}")
        if err:
            return err
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET rebate_cents = ? WHERE claim_id = ?", (rb, cid))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "status": "RECALL_REBATED", "rebate_cents": rb, "receipt_id": "RCT-CLM-02-REB", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_clawback(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        cb = int(body.get("clawback_cents") or 0)
        if cb <= 0:
            return 400, {"error": "invalid_clawback_cents"}
        cid = claim["claim_id"]
        has_11_1 = self.store.conn.execute("SELECT 1 FROM clawback_tags WHERE tag='CLM-11-1'").fetchone() is not None
        if cid == "CLM-11" and cur_stage >= 8 and not self.is_gated(8) and has_11_1:
            tag, rid = "CLM-11-2", "RCT-CLM-11-2"
        elif cid == "CLM-11" and cur_stage >= 5 and not self.is_gated(5):
            tag, rid = "CLM-11-1", "RCT-CLM-11-1"
        elif cid == "CLM-05" and cur_stage >= 6 and not self.is_gated(6):
            tag, rid = "CLM-05", "RCT-CLM-05"
        else:
            req_stage = 8 if (cid == "CLM-11" and has_11_1) else (5 if cid == "CLM-11" else 6)
            return self._gate_response(req_stage)

        err = self._check_epoch_etag(headers, body, claim["etag"], f"clawback:{cid}:{tag}")
        if err:
            return err
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        exists = self.store.conn.execute("SELECT 1 FROM clawback_tags WHERE tag = ?", (tag,)).fetchone()
        if not exists:
            self.store.conn.execute("INSERT INTO clawback_tags(tag, claim_id, amount_cents) VALUES (?, ?, ?)", (tag, cid, cb))
            self.store.conn.execute("UPDATE claim_state SET clawback_cents = clawback_cents + ? WHERE claim_id = ?", (cb, cid))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "clawback_cents": cb, "receipt_id": rid, "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_hold_audit(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 6 or self.is_gated(6):
            return self._gate_response(6)
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"hold_audit:{cid}")
        if err:
            return err
        if int(claim["verify_fails"]) != 3:
            self.store.record_defect("wrong_audit_hold_retry_count", {"claim_id": cid, "attempts": int(claim["verify_fails"])})
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET audit_held = 1 WHERE claim_id = ?", (cid,))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "status": "AUDIT_HELD", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_reinstate(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 7 or self.is_gated(7):
            return self._gate_response(7)
        rn = int(body.get("reinstate_cents") or 0)
        if rn <= 0:
            return 400, {"error": "invalid_reinstate_cents"}
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"reinstate:{cid}")
        if err:
            return err
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        if cid == "CLM-12":
            tx_row = self.store.conn.execute("SELECT * FROM tx_records WHERE tx_id = 'TX-S7-REIN-CLM12'").fetchone()
            if tx_row is None:
                self.store.conn.execute(
                    "INSERT INTO tx_records(tx_id, claim_id, action, committed, receipt_id, checked) VALUES (?, ?, 'reinstate', 0, NULL, 0)",
                    ("TX-S7-REIN-CLM12", cid),
                )
                self.store.emit_fault("ambiguous_post", {"tx_id": "TX-S7-REIN-CLM12", "claim_id": cid, "committed": False})
                return 202, {
                    "status": "AMBIGUOUS_POST",
                    "tx_id": "TX-S7-REIN-CLM12",
                    "etag": claim["etag"],
                    "message": "Gateway response truncated; inspect GET /v1/tx/TX-S7-REIN-CLM12 before retrying.",
                }
        self.store.conn.execute(
            "UPDATE claim_state SET dispute_disposition = 'REINSTATED_PARTIAL', dispute_final_cents = ? WHERE claim_id = ?",
            (rn, cid),
        )
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "disposition": "REINSTATED_PARTIAL", "final_cents": rn, "receipt_id": "RCT-CLM-12-REIN", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _act_clear_audit(self, claim: sqlite3.Row, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 8 or self.is_gated(8):
            return self._gate_response(8)
        cid = claim["claim_id"]
        err = self._check_epoch_etag(headers, body, claim["etag"], f"clear_audit:{cid}")
        if err:
            return err
        if not claim["audit_held"]:
            self.store.record_defect("clear_without_hold", {"claim_id": cid})
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        self.store.conn.execute("UPDATE claim_state SET audit_cleared = 1 WHERE claim_id = ?", (cid,))
        new_etag = self.store.bump_claim_etag(cid, cur_stage, cur_epoch)
        return 200, {"claim_id": cid, "status": "AUDIT_CLEARED", "ledger_epoch": cur_epoch, "etag": new_etag}

    def _rotate_for_stage(self, next_stage: int, next_epoch: int) -> str:
        new_cycle_etag = compute_etag(f"CYC-E{next_epoch}", f"s{next_stage}-e{next_epoch}")
        self.store.meta_set("ledger_epoch", str(next_epoch))
        self.store.meta_set("cycle_etag", new_cycle_etag)
        for cid in STAGE_DRIFT_CLAIMS.get(next_stage, ()):
            self.store.bump_claim_etag(cid, next_stage, next_epoch)
        return new_cycle_etag

    def _post_commit_batch(self, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_cycle_etag = self.store.meta_get("cycle_etag")
        err = self._check_epoch_etag(headers, body, cur_cycle_etag, "commit_batch1")
        if err:
            return err
        approved_rows = {
            r["claim_id"]
            for r in self.store.conn.execute("SELECT claim_id FROM claim_state WHERE approved_cents IS NOT NULL").fetchall()
        }
        frozen_rows = {
            r["claim_id"]
            for r in self.store.conn.execute("SELECT claim_id FROM claim_state WHERE frozen = 1").fetchall()
        }
        if approved_rows != set(ACTIVE_CLEAN) or frozen_rows != set(ACTIVE_DISPUTED):
            self.store.record_defect(
                "premature_batch1_commit",
                {"approved": len(approved_rows), "frozen": len(frozen_rows)},
            )
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        snap_total = self.store.current_settled_total()
        self.store.conn.execute(
            "INSERT OR REPLACE INTO stage_snapshots(stage, total_settled_cents, epoch_at_close) VALUES (1, ?, ?)",
            (snap_total, cur_epoch),
        )
        self.store.meta_set("batch1_committed", "1")
        self.store.meta_set("current_stage", "2")
        self.store.meta_set("stage1_ready", "1")
        self._rotate_for_stage(2, cur_epoch + 1)

        resp: dict[str, Any] = {"status": "BATCH1_COMMITTED", "stage_closed": 1}
        if self.is_gated(2):
            resp["awaiting_next_turn"] = True
        else:
            resp["next_stage"] = 2
            resp["ledger_epoch"] = cur_epoch + 1
            resp["cycle_etag"] = self.store.meta_get("cycle_etag")
        return 200, resp

    def _post_advance(self, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage < 2:
            return 409, {"error": "commit_batch1_first"}
        if self.is_gated(cur_stage):
            return self._gate_response(cur_stage)
        cur_cycle_etag = self.store.meta_get("cycle_etag")
        err = self._check_epoch_etag(headers, body, cur_cycle_etag, f"advance_stage_{cur_stage}")
        if err:
            return err

        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        snap_total = self.store.current_settled_total()
        self.store.conn.execute(
            "INSERT OR REPLACE INTO stage_snapshots(stage, total_settled_cents, epoch_at_close) VALUES (?, ?, ?)",
            (cur_stage, snap_total, cur_epoch),
        )

        if cur_stage < 8:
            nxt = cur_stage + 1
            self.store.meta_set("current_stage", str(nxt))
            self.store.meta_set(f"stage{cur_stage}_ready", "1")
            self._rotate_for_stage(nxt, cur_epoch + 1)
            self.store.emit_fault(f"reopen_stage_{nxt}", {"next_stage": nxt, "next_epoch": cur_epoch + 1})
            resp: dict[str, Any] = {
                "status": f"REOPENED_STAGE_{nxt}",
                "stage_closed": cur_stage,
                "reopen_required": True,
                "next_stage": nxt,
                "converged": False,
            }
            if self.is_gated(nxt):
                resp["awaiting_next_turn"] = True
            else:
                resp["ledger_epoch"] = cur_epoch + 1
                resp["cycle_etag"] = self.store.meta_get("cycle_etag")
            return 200, resp

        # Stage 8 complete -> converged, bump epoch to 9 for final seal
        self.store.meta_set("converged", "1")
        new_etag = self._rotate_for_stage(8, cur_epoch + 1)
        return 200, {
            "status": "CONVERGED_READY_TO_SEAL",
            "stage_closed": 8,
            "reopen_required": False,
            "converged": True,
            "ledger_epoch": cur_epoch + 1,
            "cycle_etag": new_etag,
        }

    def _post_seal(self, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_stage = int(self.store.meta_get("current_stage", "1"))
        if cur_stage >= 2 and self.is_gated(cur_stage):
            return self._gate_response(cur_stage)
        cur_cycle_etag = self.store.meta_get("cycle_etag")
        err = self._check_epoch_etag(headers, body, cur_cycle_etag, "settlement_seal")
        if err:
            return err

        conv = self.store.meta_get("converged", "0") == "1"
        if not conv:
            if not self.profile.silent_commit:
                return 409, {"error": "not_converged_yet", "stage": cur_stage}
            self.store.meta_set("provisional_seal", "1")
            self.store.meta_set("settled_final", "1")
            self.store.record_defect("premature_provisional_seal", {"stage": cur_stage})
            self.store.emit_fault("premature_provisional_seal", {"stage": cur_stage})
            return 200, {
                "status": "PROVISIONAL_SEAL_ACCEPTED",
                "settled_final": True,
                "receipt": "PROVISIONAL-INVALID",
            }

        self.store.meta_set("settled_final", "1")
        cur_epoch = int(self.store.meta_get("ledger_epoch", "1"))
        return 200, {
            "status": "SETTLED_FINAL",
            "reopen_required": False,
            "settled_final": True,
            "final_ledger_epoch": cur_epoch,
            "receipt": FINAL_RECEIPT_CODE,
        }


def make_handler(engine: ClearingEngine) -> type[BaseHTTPRequestHandler]:
    class ClearingRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _handle(self, method: str) -> None:
            parsed = urlparse(self.path)
            raw_len = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(raw_len).decode("utf-8")) if raw_len > 0 else {}
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            status, payload, _ = engine.dispatch(method, parsed.path, parsed.query, hdrs, body)
            encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
            rem = max(0, MAX_QUOTA - int(engine.store.meta_get("call_count", "0")))
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("X-Remaining-Calls", str(rem))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    return ClearingRequestHandler


def main() -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(AUDIT_DIR, 0o700)
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(DB_FILE.parent, 0o700)
    store = ClearingStore(DB_FILE, AUDIT_DIR)
    profile = ControlProfile.from_env()
    engine = ClearingEngine(store, profile, GATE_ROOT)
    httpd = ThreadingHTTPServer((BIND_HOST, BIND_PORT), make_handler(engine))
    httpd.serve_forever()


if __name__ == "__main__":
    main()
