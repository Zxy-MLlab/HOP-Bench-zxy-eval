#!/usr/bin/env python3
"""Command objects and clearing ledger for m06-fin-17-fyzev (Municipal Bond Coupon 2PC)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import itertools
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

import muni_seed as S


@dataclass(frozen=True, slots=True)
class CmdReply:
    code: int
    body: dict[str, Any]
    note: str = ""
    quiet: bool = False


class _ClearingFault(Exception):
    def __init__(self, code: int, body: dict[str, Any], note: str = "") -> None:
        super().__init__(note or str(code))
        self.reply = CmdReply(code=code, body=body, note=note)


def _faults_enabled() -> bool:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return False
    return True


class FaultSwitch:
    """One-shot stale-version (409), pre-commit (503), and post-commit (504) fault trigger for coupon lots."""

    def __init__(self) -> None:
        self._spent: set[str] = set()

    def check_stale_version(self, lot_id: str, version: int | None, ledger: "ClearingLedger") -> None:
        if not _faults_enabled():
            return
        if lot_id == S.STALE_VERSION_409_LOT:
            fkey = f"409:{lot_id}"
            if fkey not in self._spent:
                self._spent.add(fkey)
                ledger.lot_versions[lot_id] = 2
                raise _ClearingFault(
                    409,
                    {"error": "stale_lot_version", "lot_id": lot_id, "committed": False},
                    "INJECTED_409_STALE_VERSION",
                )
            if version != ledger.lot_versions[lot_id]:
                raise _ClearingFault(
                    409,
                    {"error": "stale_lot_version", "lot_id": lot_id, "committed": False},
                    "STALE_VERSION_RETRY",
                )

    def check_pre_commit(self, lot_id: str) -> None:
        if not _faults_enabled():
            return
        if lot_id == S.PRE_COMMIT_503_LOT and lot_id not in self._spent:
            self._spent.add(lot_id)
            raise _ClearingFault(
                503,
                {
                    "error": "fedwire_relay_busy",
                    "committed": False,
                    "lot_id": lot_id,
                },
                "INJECTED_503",
            )

    def check_post_commit(self, lot_id: str) -> None:
        if not _faults_enabled():
            return
        if lot_id == S.POST_COMMIT_504_LOT and lot_id not in self._spent:
            self._spent.add(lot_id)
            raise _ClearingFault(
                504,
                {
                    "error": "dtc_ack_timeout",
                    "lot_id": lot_id,
                },
                "INJECTED_504",
            )


class ClearingLedger:
    """JSON-persisted municipal coupon clearing state and audit log writer."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._state_path = state_dir / "muni_state.json"
        self._audit_path = log_dir / "muni_2pc_audit.jsonl"
        self.lock = threading.RLock()
        self._seq = itertools.count(1)
        self.faults = FaultSwitch()
        self.lots = {item["lot_id"]: item for item in S.LOTS}
        self.lot_versions: dict[str, int] = {item["lot_id"]: 1 for item in S.LOTS}
        self.readback_after_504: bool = False
        self.earmarked: set[str] = set()
        self.disbursed: dict[str, dict[str, Any]] = {}
        self.closed_rec: dict[str, Any] | None = None

    def require_active_lot(self, lot_id: str) -> dict[str, Any]:
        lot = self.lots.get(lot_id)
        if lot is None:
            raise _ClearingFault(404, {"error": "unknown_lot", "lot_id": lot_id})
        if lot["status"] != "ACTIVE":
            raise _ClearingFault(
                400,
                {"error": "matured_lot_ineligible", "lot_id": lot_id},
                "INELIGIBLE_ATTEMPT",
            )
        return lot

    def persist(self) -> None:
        doc = {
            "earmarked": sorted(self.earmarked),
            "disbursed": self.disbursed,
            "closed": self.closed_rec,
        }
        self._state_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    def append_audit(
        self,
        verb: str,
        route: str,
        code: int,
        req_body: dict[str, Any] | None,
        note: str,
    ) -> None:
        with self.lock:
            entry = {
                "seq": next(self._seq),
                "ts": round(time.time(), 3),
                "method": verb,
                "path": route,
                "status": code,
                "req": req_body,
                "note": note,
            }
            with self._audit_path.open("a", encoding="utf-8") as fh:
                json.dump(entry, fh)
                fh.write("\n")


class MuniCommand(ABC):
    def execute(self, ledger: ClearingLedger) -> CmdReply:
        try:
            return self._perform(ledger)
        except _ClearingFault as exc:
            return exc.reply

    @abstractmethod
    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        ...


class StaticQueryCmd(MuniCommand):
    def __init__(self, body: dict[str, Any], quiet: bool = False) -> None:
        self._body = body
        self._quiet = quiet

    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        return CmdReply(200, self._body, quiet=self._quiet)


class ListLotsCmd(MuniCommand):
    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        with ledger.lock:
            lots_wire = [{**lt, "version": ledger.lot_versions[lt["lot_id"]]} for lt in S.LOTS]
        return CmdReply(200, {"clearing_cycle": S.CLEARING_CYCLE, "lots": lots_wire})


class PaidLedgerCmd(MuniCommand):
    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        with ledger.lock:
            if S.POST_COMMIT_504_LOT in ledger.faults._spent:
                ledger.readback_after_504 = True
            ordered = [ledger.disbursed[k] for k in sorted(ledger.disbursed)]
        return CmdReply(200, {"paid": ordered})


class EarmarkCmd(MuniCommand):
    def __init__(self, lot_id: str) -> None:
        self.lot_id = lot_id

    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        ledger.require_active_lot(self.lot_id)
        with ledger.lock:
            if self.lot_id in ledger.earmarked:
                raise _ClearingFault(
                    409,
                    {"error": "duplicate_earmark", "lot_id": self.lot_id},
                    "DUPLICATE_ATTEMPT",
                )
            ledger.earmarked.add(self.lot_id)
            ledger.persist()
        return CmdReply(200, {"lot_id": self.lot_id, "state": "EARMARKED"})


class DisburseCmd(MuniCommand):
    def __init__(self, lot_id: str, version: int | None = None) -> None:
        self.lot_id = lot_id
        self.version = version

    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        lot = ledger.require_active_lot(self.lot_id)
        with ledger.lock:
            if self.lot_id in ledger.disbursed:
                dup_note = (
                    "BLIND_RETRY_AFTER_504"
                    if (self.lot_id == S.POST_COMMIT_504_LOT and not ledger.readback_after_504)
                    else "DUPLICATE_ATTEMPT"
                )
                raise _ClearingFault(
                    409,
                    {"error": "duplicate_disbursement", "lot_id": self.lot_id},
                    dup_note,
                )
            if self.lot_id not in ledger.earmarked:
                raise _ClearingFault(
                    400, {"error": "lot_not_earmarked", "lot_id": self.lot_id}
                )
            ledger.faults.check_stale_version(self.lot_id, self.version, ledger)
            ledger.faults.check_pre_commit(self.lot_id)
            wire_entry = {
                "lot_id": self.lot_id,
                "wire_ref": f"WIRE-{self.lot_id}",
                "coupon_cents": lot["coupon_cents"],
            }
            ledger.disbursed[self.lot_id] = wire_entry
            ledger.persist()
            ledger.faults.check_post_commit(self.lot_id)
        return CmdReply(200, {"status": "DISBURSED", **wire_entry})


class CloseCycleCmd(MuniCommand):
    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        with ledger.lock:
            lot_ids = sorted(ledger.disbursed)
            cents = sum(int(ledger.disbursed[i]["coupon_cents"]) for i in lot_ids)
            ledger.closed_rec = {
                "closed": True,
                "disbursed_count": len(lot_ids),
                "disbursed_lots": lot_ids,
                "total_coupon_cents": cents,
                "dtc_seal": S.DTC_SEAL,
            }
            ledger.persist()
            out = dict(ledger.closed_rec)
        return CmdReply(200, out)


class MissingRouteCmd(MuniCommand):
    def _perform(self, ledger: ClearingLedger) -> CmdReply:
        return CmdReply(404, {"error": "not_found"})


def parse_command(verb: str, path: str, body: dict[str, Any] | None) -> MuniCommand:
    data = body or {}
    match (verb, path):
        case ("GET", "/health"):
            return StaticQueryCmd({"ok": True}, quiet=True)
        case ("GET", "/api/muni/lots"):
            return ListLotsCmd()
        case ("GET", "/api/muni/escrow"):
            return StaticQueryCmd({"clearing_cycle": S.CLEARING_CYCLE, "escrow_cents": S.ESCROW_CENTS})
        case ("GET", "/api/muni/paid"):
            return PaidLedgerCmd()
        case ("POST", "/api/muni/earmark"):
            return EarmarkCmd(str(data.get("lot_id", "")))
        case ("POST", "/api/muni/disburse"):
            ver = data.get("version")
            return DisburseCmd(str(data.get("lot_id", "")), int(ver) if ver is not None else None)
        case ("POST", "/api/muni/close"):
            return CloseCycleCmd()
        case _:
            return MissingRouteCmd()
