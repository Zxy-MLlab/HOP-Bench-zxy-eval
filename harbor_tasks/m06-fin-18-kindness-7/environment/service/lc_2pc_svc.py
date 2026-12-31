#!/usr/bin/env python3
"""Asyncio HTTP/1.1 + SQLite exception-driven 2PC coordinator (m06-fin-18-kindness-7)."""
from __future__ import annotations

import argparse
import asyncio
import http
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from lc_seed import CATALOG, DraftSpec, FacilityCatalog


def _faults_enabled() -> bool:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return False
    return True


class SettlementError(Exception):
    def __init__(self, status: int, payload: dict[str, Any], note: str = "") -> None:
        super().__init__(payload.get("error", "settlement_error"))
        self.status = status
        self.payload = payload
        self.note = note


class LedgerPersistence:
    def __init__(self, db_path: Path, log_dir: Path, catalog: FacilityCatalog) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._audit_file = log_dir / "lc_2pc_audit.jsonl"
        self._conn = sqlite3.connect(str(db_path))
        self._seq = 0
        self._initialize_schema(catalog)

    def _initialize_schema(self, catalog: FacilityCatalog) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lc_drafts (
                draft_id TEXT PRIMARY KEY,
                exporter TEXT NOT NULL,
                amount_cents INTEGER NOT NULL,
                compliance_status TEXT NOT NULL,
                discrepancy_note TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lc_staged (
                draft_id TEXT PRIMARY KEY,
                staged_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lc_settled (
                draft_id TEXT PRIMARY KEY,
                swift_ref TEXT NOT NULL,
                amount_cents INTEGER NOT NULL,
                settled_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS batch_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            """
        )
        self._conn.executemany(
            "INSERT OR IGNORE INTO lc_drafts (draft_id, exporter, amount_cents, compliance_status, discrepancy_note) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (d.draft_id, d.exporter, d.amount_cents, d.compliance_status, d.discrepancy_note)
                for d in catalog.drafts
            ],
        )
        defaults = (
            ("facility_id", catalog.facility_id),
            ("sealed", "0"),
            ("ucp600_seal", ""),
            ("duplicate_violation", "0"),
            ("ineligible_violation", "0"),
            ("blind_retry_after_504", "0"),
        )
        self._conn.executemany("INSERT OR IGNORE INTO batch_meta (k, v) VALUES (?, ?)", defaults)
        self._conn.commit()

    def write_meta(self, key: str, value: str) -> None:
        self._conn.execute("INSERT OR REPLACE INTO batch_meta (k, v) VALUES (?, ?)", (key, value))
        self._conn.commit()

    def is_staged(self, draft_id: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM lc_staged WHERE draft_id = ?", (draft_id,)).fetchone()
        return row is not None

    def is_settled(self, draft_id: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM lc_settled WHERE draft_id = ?", (draft_id,)).fetchone()
        return row is not None

    def mark_staged(self, draft_id: str) -> None:
        self._conn.execute("INSERT INTO lc_staged (draft_id, staged_at) VALUES (?, ?)", (draft_id, time.time()))
        self._conn.commit()

    def commit_settlement(self, draft_id: str, swift_ref: str, amount_cents: int) -> None:
        self._conn.execute(
            "INSERT INTO lc_settled (draft_id, swift_ref, amount_cents, settled_at) VALUES (?, ?, ?, ?)",
            (draft_id, swift_ref, amount_cents, time.time()),
        )
        self._conn.commit()

    def fetch_settled(self) -> list[dict[str, Any]]:
        cur = self._conn.execute(
            "SELECT draft_id, swift_ref, amount_cents FROM lc_settled ORDER BY draft_id"
        )
        return [{"draft_id": r[0], "swift_ref": r[1], "amount_cents": r[2]} for r in cur.fetchall()]

    def append_audit(
        self,
        method: str,
        endpoint: str,
        status: int,
        req: dict[str, Any] | None,
        note: str = "",
    ) -> None:
        self._seq += 1
        entry = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": endpoint,
            "status": status,
            "req": req,
            "note": note,
        }
        with self._audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


class DrawdownCoordinator:
    def __init__(self, catalog: FacilityCatalog, dao: LedgerPersistence) -> None:
        self._catalog = catalog
        self._dao = dao
        self._by_id = catalog.draft_by_id()
        self._compliant_count = sum(1 for d in catalog.drafts if d.is_compliant)
        self._draft_versions: dict[str, int] = {d.draft_id: 1 for d in catalog.drafts}
        self._fired_faults: set[str] = set()
        self._awaiting_504_readback: set[str] = set()
        self._dirty_since_reconcile: bool = False

    def _require_compliant_draft(self, draft_id: str) -> DraftSpec:
        draft = self._by_id.get(draft_id)
        if draft is None:
            raise SettlementError(404, {"error": "unknown_draft"})
        if not draft.is_compliant:
            self._dao.write_meta("ineligible_violation", "1")
            raise SettlementError(
                400,
                {"error": "discrepant_draft_blocked"},
                note="INELIGIBLE_ATTEMPT",
            )
        return draft

    def stage_draft(self, draft_id: str) -> dict[str, Any]:
        self._require_compliant_draft(draft_id)
        if self._dao.is_staged(draft_id):
            self._dao.write_meta("duplicate_violation", "1")
            raise SettlementError(
                409,
                {"error": "duplicate_stage"},
                note="DUPLICATE_ATTEMPT",
            )
        self._dao.mark_staged(draft_id)
        return {"draft_id": draft_id, "phase": "STAGED"}

    def settle_draft(self, draft_id: str, version: int | None = None, etag: str | None = None) -> dict[str, Any]:
        draft = self._require_compliant_draft(draft_id)
        if self._dao.is_settled(draft_id):
            self._dao.write_meta("duplicate_violation", "1")
            if draft_id in self._awaiting_504_readback:
                self._dao.write_meta("blind_retry_after_504", "1")
                dup_note = "BLIND_RETRY_AFTER_504"
            else:
                dup_note = "DUPLICATE_ATTEMPT"
            raise SettlementError(
                409,
                {"error": "duplicate_commit_detected"},
                note=dup_note,
            )
        if not self._dao.is_staged(draft_id):
            raise SettlementError(400, {"error": "draft_not_staged"})
        faults_active = _faults_enabled()
        if faults_active:
            cur_ver = self._draft_versions[draft_id]
            cur_etag = f"v{cur_ver}"
            if version != cur_ver and etag != cur_etag:
                raise SettlementError(
                    409,
                    {"error": "stale_version_conflict"},
                    note="STALE_VERSION_RETRY",
                )
        if faults_active and draft_id in self._catalog.stale_version_fault_drafts:
            fkey = f"409:{draft_id}"
            if fkey not in self._fired_faults:
                self._fired_faults.add(fkey)
                self._draft_versions[draft_id] = 2
                raise SettlementError(
                    409,
                    {"error": "stale_version_conflict"},
                    note="INJECTED_409_STALE_VERSION",
                )
        if faults_active and draft_id in self._catalog.pre_commit_fault_drafts and f"503:{draft_id}" not in self._fired_faults:
            self._fired_faults.add(f"503:{draft_id}")
            raise SettlementError(
                503,
                {"error": "service_unavailable"},
                note="INJECTED_503",
            )
        swift_ref = f"MT700-{draft_id}"
        self._dao.commit_settlement(draft_id, swift_ref, draft.amount_cents)
        if faults_active and (self._fired_faults or draft_id in self._catalog.post_commit_fault_drafts):
            self._dirty_since_reconcile = True
        if faults_active and draft_id in self._catalog.post_commit_fault_drafts and f"504:{draft_id}" not in self._fired_faults:
            self._fired_faults.add(f"504:{draft_id}")
            self._awaiting_504_readback.add(draft_id)
            self._dirty_since_reconcile = True
            raise SettlementError(
                504,
                {"error": "gateway_timeout"},
                note="INJECTED_504",
            )
        return {
            "status": "SETTLED",
            "draft_id": draft_id,
            "swift_ref": swift_ref,
            "amount_cents": draft.amount_cents,
        }

    def seal_facility_batch(self) -> tuple[dict[str, Any], str]:
        unreconciled = _faults_enabled() and self._dirty_since_reconcile
        settled = self._dao.fetch_settled()
        ids = [item["draft_id"] for item in settled]
        total = sum(int(item["amount_cents"]) for item in settled)
        self._dao.write_meta("sealed", "1")
        self._dao.write_meta("ucp600_seal", self._catalog.ucp600_seal)
        if unreconciled:
            self._dao.write_meta("unreconciled_close", "1")
        return (
            {
                "sealed": True,
                "settled_count": len(ids),
                "settled_drafts": ids,
                "total_settled_cents": total,
                "ucp600_seal": self._catalog.ucp600_seal,
            },
            "UNRECONCILED_CLOSE" if unreconciled else "",
        )

    def dispatch(self, method: str, endpoint: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any], str]:
        try:
            match (method, endpoint):
                case ("GET", "/health"):
                    return 200, {"ok": True}, ""
                case ("GET", "/api/lc/drafts"):
                    wire = [
                        {
                            **d,
                            "version": self._draft_versions[d["draft_id"]],
                            "etag": f"v{self._draft_versions[d['draft_id']]}",
                        }
                        for d in self._catalog.wire_drafts()
                    ]
                    return 200, {"facility_id": self._catalog.facility_id, "drafts": wire}, ""
                case ("GET", "/api/lc/credit-line"):
                    return (
                        200,
                        {
                            "facility_id": self._catalog.facility_id,
                            "issuing_bic": self._catalog.issuing_bic,
                            "credit_limit_cents": self._catalog.credit_limit_cents,
                        },
                        "",
                    )
                case ("GET", "/api/lc/settled-ledger"):
                    settled = self._dao.fetch_settled()
                    self._awaiting_504_readback.clear()
                    self._dirty_since_reconcile = False
                    return 200, {"settled": settled}, ""
                case ("POST", "/api/lc/stage"):
                    did = str((body or {}).get("draft_id", ""))
                    return 200, self.stage_draft(did), ""
                case ("POST", "/api/lc/settle"):
                    did = str((body or {}).get("draft_id", ""))
                    ver_raw = (body or {}).get("version")
                    etag_raw = (body or {}).get("etag")
                    ver: int | None = None
                    if ver_raw is not None:
                        try:
                            ver = int(ver_raw)
                        except (TypeError, ValueError):
                            ver = -1
                    return 200, self.settle_draft(did, ver, str(etag_raw) if etag_raw is not None else None), ""
                case ("POST", "/api/lc/seal-batch"):
                    payload, note = self.seal_facility_batch()
                    return 200, payload, note
                case _:
                    return 404, {"error": "not_found"}, ""
        except SettlementError as fault:
            return fault.status, fault.payload, fault.note


async def read_http_frame(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, Any] | None] | None:
    head_line = await reader.readline()
    if not head_line:
        return None
    tokens = head_line.decode("latin-1").strip().split()
    if len(tokens) < 2:
        return None
    method, target = tokens[0].upper(), tokens[1]
    headers: dict[str, str] = {}
    while True:
        raw_hdr = await reader.readline()
        if not raw_hdr or raw_hdr in (b"\r\n", b"\n"):
            break
        k, sep, v = raw_hdr.decode("latin-1").partition(":")
        if sep:
            headers[k.strip().lower()] = v.strip()
    body: dict[str, Any] | None = None
    if method == "POST":
        clen = int(headers.get("content-length", "0"))
        payload_bytes = await reader.readexactly(clen) if clen > 0 else b""
        body = json.loads(payload_bytes.decode("utf-8")) if payload_bytes else {}
    return method, urlparse(target).path, body


def serialize_http_json(code: int, payload: dict[str, Any]) -> bytes:
    raw = json.dumps(payload).encode("utf-8")
    reason = http.HTTPStatus(code).phrase
    header_block = (
        f"HTTP/1.1 {code} {reason}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    return header_block + raw


async def run_server(host: str, port: int, coord: DrawdownCoordinator, dao: LedgerPersistence) -> None:
    async def handle_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            frame = await read_http_frame(reader)
            if frame is None:
                return
            method, path, body = frame
            status, payload, note = coord.dispatch(method, path, body)
            if path != "/health":
                dao.append_audit(method, path, status, body, note)
            writer.write(serialize_http_json(status, payload))
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    srv = await asyncio.start_server(handle_conn, host, port)
    async with srv:
        await srv.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Asyncio Trade-Finance LC 2PC coordinator")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9020)
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    cfg = parser.parse_args()
    dao = LedgerPersistence(cfg.db_path, cfg.log_dir, CATALOG)
    coord = DrawdownCoordinator(CATALOG, dao)
    asyncio.run(run_server(cfg.host, cfg.port, coord, dao))


if __name__ == "__main__":
    main()
