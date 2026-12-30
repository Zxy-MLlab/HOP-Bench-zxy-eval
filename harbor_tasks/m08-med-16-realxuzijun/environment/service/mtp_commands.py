"""Command-pattern action classes and SQLite store for Trauma MTP Handoff (m08-med-16-realxuzijun)."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path

from mtp_bays import GENESIS_DIGEST, OPENING_BAYS, PHASE_ORDER, PHASE_ORDERS


def hash_phase_handoff(phase: str, parent_digest: str, bays: dict) -> str:
    body = {"phase": phase, "parent_digest": parent_digest, "bays": bays}
    packed = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(packed).hexdigest()[:24]


class MtpLedger:
    """Thread-safe persistence and workspace wipe controller for MTP commands."""

    def __init__(self, db_path: Path, log_dir: Path, workspace: Path) -> None:
        self.db_path = db_path
        self.workspace = workspace
        self.audit_path = log_dir / "audit.jsonl"
        self.mutex = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap()
        self._seq = self._load_seq()

    def _bootstrap(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS mtp_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS phase_handoffs ("
                "phase TEXT PRIMARY KEY, parent_digest TEXT NOT NULL, "
                "handoff_digest TEXT NOT NULL, bays_json TEXT NOT NULL, "
                "committed_at REAL NOT NULL)"
            )
            for k, v in (("opening_locked", "0"), ("closed", "0"), ("wipe_count", "0")):
                conn.execute("INSERT OR IGNORE INTO mtp_meta (k, v) VALUES (?, ?)", (k, v))
            conn.commit()

    def _load_seq(self) -> int:
        if not self.audit_path.exists():
            return 0
        return len([ln for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()])

    def write_audit(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
        self._seq += 1
        line = json.dumps(
            {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "detail": detail or {},
            },
            separators=(",", ":"),
        )
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def meta_get(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM mtp_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def meta_set(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO mtp_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, value),
        )

    def fetch_handoffs(self, conn: sqlite3.Connection) -> dict[str, dict]:
        rows = conn.execute(
            "SELECT phase, parent_digest, handoff_digest, bays_json FROM phase_handoffs"
        ).fetchall()
        return {
            ph: {
                "phase": ph,
                "parent_digest": pd,
                "handoff_digest": hd,
                "bays": json.loads(bj),
            }
            for ph, pd, hd, bj in rows
        }

    def wipe_work(self) -> int:
        wdir = self.workspace / "work"
        wdir.mkdir(parents=True, exist_ok=True)
        removed = 0
        for item in list(wdir.iterdir()):
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
            else:
                item.unlink()
            removed += 1
        return removed


class CmdResult:
    __slots__ = ("status", "body", "detail", "audit")

    def __init__(self, status: int, body: dict, detail: dict | None = None, audit: bool = True) -> None:
        self.status = status
        self.body = body
        self.detail = detail
        self.audit = audit


class BaseMtpCmd(ABC):
    @abstractmethod
    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        raise NotImplementedError


class HealthCmd(BaseMtpCmd):
    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        return CmdResult(200, {"status": "ok", "service": "mtp_ho"}, audit=False)


class StatusCmd(BaseMtpCmd):
    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        hfs = ledger.fetch_handoffs(conn)
        return CmdResult(
            200,
            {
                "opening_locked": ledger.meta_get(conn, "opening_locked") == "1",
                "closed": ledger.meta_get(conn, "closed") == "1",
                "wipe_count": int(ledger.meta_get(conn, "wipe_count") or "0"),
                "committed_phases": [p for p in PHASE_ORDER if p in hfs],
            },
        )


class OpenCmd(BaseMtpCmd):
    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        if ledger.meta_get(conn, "opening_locked") == "1":
            return CmdResult(403, {"error": "opening_locked_after_ed_arrival_handoff"})
        return CmdResult(
            200,
            {
                "genesis_digest": GENESIS_DIGEST,
                "phase_order": list(PHASE_ORDER),
                "bays": OPENING_BAYS,
            },
        )


class OrdersCmd(BaseMtpCmd):
    def __init__(self, phase: str) -> None:
        self._phase = phase

    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        if self._phase not in PHASE_ORDERS:
            return CmdResult(404, {"error": f"unknown_phase:{self._phase}"})
        return CmdResult(
            200,
            {"phase": self._phase, "orders": PHASE_ORDERS[self._phase]},
            detail={"phase": self._phase},
        )


class CheckpointCmd(BaseMtpCmd):
    def __init__(self, phase: str) -> None:
        self._phase = phase

    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        hfs = ledger.fetch_handoffs(conn)
        if self._phase not in hfs:
            return CmdResult(404, {"error": f"checkpoint_not_found:{self._phase}"})
        return CmdResult(200, hfs[self._phase], detail={"phase": self._phase})


class HandoffCmd(BaseMtpCmd):
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def _normalize_bays(self, phase: str, bays: object) -> tuple[dict | None, CmdResult | None]:
        if not isinstance(bays, dict) or set(bays.keys()) != set(OPENING_BAYS.keys()):
            return None, CmdResult(400, {"error": "bays_incomplete"}, detail={"phase": phase})
        normalized: dict[str, dict] = {}
        for bid in sorted(OPENING_BAYS.keys()):
            entry = bays[bid]
            if not isinstance(entry, dict):
                return None, CmdResult(400, {"error": f"invalid_entry:{bid}"}, detail={"phase": phase})
            try:
                normalized[bid] = {
                    "prbc_units": int(entry["prbc_units"]),
                    "ffp_units": int(entry["ffp_units"]),
                    "plt_packs": int(entry["plt_packs"]),
                    "crystalloid_ml": int(entry["crystalloid_ml"]),
                    "lactate_mmol": round(float(entry["lactate_mmol"]), 1),
                    "mtp_alert": str(entry["mtp_alert"]),
                }
            except (KeyError, TypeError, ValueError):
                return None, CmdResult(400, {"error": f"malformed_fields:{bid}"}, detail={"phase": phase})
        return normalized, None

    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        phase = self._payload.get("phase")
        parent_digest = self._payload.get("parent_digest")
        bays = self._payload.get("bays")

        if phase not in PHASE_ORDER:
            return CmdResult(400, {"error": "invalid_phase"}, detail={"phase": phase})

        hfs = ledger.fetch_handoffs(conn)
        if phase in hfs:
            return CmdResult(409, {"error": f"phase_already_committed:{phase}"}, detail={"phase": phase})

        slot = len(hfs)
        if PHASE_ORDER[slot] != phase:
            return CmdResult(
                409,
                {"error": "out_of_order_phase", "expected_phase": PHASE_ORDER[slot]},
                detail={"phase": phase, "expected_phase": PHASE_ORDER[slot]},
            )

        expected_parent = GENESIS_DIGEST if slot == 0 else hfs[PHASE_ORDER[slot - 1]]["handoff_digest"]
        if parent_digest != expected_parent:
            return CmdResult(
                409,
                {"error": "parent_digest_mismatch"},
                detail={"phase": phase, "reason": "parent_digest_mismatch"},
            )

        clean_bays, err = self._normalize_bays(phase, bays)
        if err is not None:
            return err
        assert clean_bays is not None

        digest = hash_phase_handoff(phase, parent_digest, clean_bays)
        conn.execute(
            "INSERT INTO phase_handoffs (phase, parent_digest, handoff_digest, bays_json, committed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (phase, parent_digest, digest, json.dumps(clean_bays, sort_keys=True), time.time()),
        )
        ledger.meta_set(conn, "opening_locked", "1")
        next_wipe = int(ledger.meta_get(conn, "wipe_count") or "0") + 1
        ledger.meta_set(conn, "wipe_count", str(next_wipe))
        conn.commit()
        removed = ledger.wipe_work()

        return CmdResult(
            200,
            {
                "phase": phase,
                "parent_digest": parent_digest,
                "handoff_digest": digest,
                "opening_locked": True,
                "workspace_work_wiped": True,
                "wiped_entries": removed,
            },
            detail={"phase": phase, "handoff_digest": digest, "wiped_entries": removed},
        )


class FinalizeCmd(BaseMtpCmd):
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        hfs = ledger.fetch_handoffs(conn)
        if "ICU_STABILIZE" not in hfs:
            return CmdResult(409, {"error": "icu_stabilize_handoff_required"})
        if ledger.meta_get(conn, "closed") == "1":
            return CmdResult(409, {"error": "already_closed"})
        final_digest = self._payload.get("final_digest")
        if final_digest != hfs["ICU_STABILIZE"]["handoff_digest"]:
            return CmdResult(409, {"error": "final_digest_mismatch"})
        ledger.meta_set(conn, "closed", "1")
        conn.commit()
        chain = {p: hfs[p]["handoff_digest"] for p in PHASE_ORDER}
        return CmdResult(200, {"closed": True, "phase_digests": chain}, detail={"final_digest": final_digest})


class ErrorCmd(BaseMtpCmd):
    def __init__(self, status: int, message: str) -> None:
        self._status = status
        self._message = message

    def run(self, ledger: MtpLedger, conn: sqlite3.Connection) -> CmdResult:
        return CmdResult(self._status, {"error": self._message})
