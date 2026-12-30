#!/usr/bin/env python3
"""Root-isolated Asyncio HTTP/1.1 + SQLite SIEM alert-suppression daemon (m04-sec-03-kindness-7)."""
from __future__ import annotations

import argparse
import asyncio
import http
import json
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import siem_seed as catalog


class SiemDatabase:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._audit_path = log_dir / "siem_audit.jsonl"
        self._conn = sqlite3.connect(state_dir / "siem_audit.db")
        self._seq = 0
        self._prepare_tables()

    def _prepare_tables(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS siem_tenants (
                tenant_id TEXT PRIMARY KEY,
                cluster TEXT,
                suppressed_rules INTEGER,
                rule_weight INTEGER
            );
            CREATE TABLE IF NOT EXISTS half_checkpoints (
                half_id TEXT PRIMARY KEY,
                quarters_json TEXT,
                directive_ids_json TEXT,
                ts REAL
            );
            CREATE TABLE IF NOT EXISTS reconciliations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                active_json TEXT,
                offboarded_json TEXT,
                total_exposure INTEGER,
                ts REAL
            );
            CREATE TABLE IF NOT EXISTS audit_seals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                total_exposure INTEGER,
                seal_token TEXT,
                ts REAL
            );
            """
        )
        rows = [
            (t["tenant_id"], t["cluster"], t["suppressed_rules"], t["rule_weight"])
            for t in catalog.TENANTS
        ]
        self._conn.executemany(
            "INSERT OR REPLACE INTO siem_tenants VALUES (?, ?, ?, ?)",
            rows,
        )
        self._conn.commit()

    def append_audit(self, method: str, path: str, status: int, body: dict[str, Any] | None) -> None:
        self._seq += 1
        line = json.dumps(
            {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": body,
            }
        )
        with self._audit_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def upsert_checkpoint(self, half_id: str, quarters: list[str], directive_ids: list[str]) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO half_checkpoints VALUES (?, ?, ?, ?)",
            (half_id, json.dumps(quarters), json.dumps(directive_ids), round(time.time(), 3)),
        )
        self._conn.commit()

    def insert_reconciliation(self, active: list[str], offboarded: list[str], exposure: int) -> None:
        self._conn.execute(
            "INSERT INTO reconciliations (active_json, offboarded_json, total_exposure, ts) VALUES (?, ?, ?, ?)",
            (json.dumps(sorted(active)), json.dumps(sorted(offboarded)), int(exposure), round(time.time(), 3)),
        )
        self._conn.commit()

    def insert_seal(self, exposure: int) -> None:
        self._conn.execute(
            "INSERT INTO audit_seals (total_exposure, seal_token, ts) VALUES (?, ?, ?)",
            (int(exposure), catalog.SEAL_TOKEN, round(time.time(), 3)),
        )
        self._conn.commit()


def synthesize_quarter_feed(qid: str) -> dict[str, Any]:
    quarters = catalog.POLICY["quarters"]
    idx = quarters.index(qid)
    slot = 118 + idx * 7
    events: list[dict[str, Any]] = []
    for n in range(1, 255):
        events.append(
            {
                "tag": "TELEMETRY_HEARTBEAT",
                "quarter": qid,
                "seq": n,
                "collector": f"siem-ingestor-{qid.lower()}-{(n % 7) + 1:02d}",
                "detail": (
                    f"[{qid} SIEM Rule-Audit Tick #{n:03d}] Correlation pipeline latency nominal at "
                    f"{14 + (n % 19)}ms across shard #{n % 11}; suppression baseline hash verified "
                    "with zero unapproved rule mutators or tenant scope overrides detected."
                ),
            }
        )
    events.insert(slot, catalog.DIRECTIVES[qid])
    return {"quarter": qid, "record_count": len(events), "events": events}


def route_request(
    db: SiemDatabase,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    segments = [seg for seg in path.split("/") if seg]
    match (method, segments):
        case ("GET", ["health"]):
            return 200, {"ok": True}
        case ("GET", ["api", "siem", "policy"]):
            return 200, catalog.POLICY
        case ("GET", ["api", "siem", "tenants"]):
            return 200, {"tenants": catalog.TENANTS}
        case ("GET", ["api", "siem", "quarter", raw_qid]):
            qid = raw_qid.upper()
            if qid not in catalog.DIRECTIVES:
                return 404, {"error": "unknown_quarter"}
            return 200, synthesize_quarter_feed(qid)
        case ("POST", ["api", "siem", "checkpoint", raw_hid]) if raw_hid.upper() in ("H1", "H2"):
            hid = raw_hid.upper()
            data = body or {}
            db.upsert_checkpoint(hid, data.get("quarters") or [], data.get("directive_ids") or [])
            return 200, {"checkpoint": hid, "recorded": True}
        case ("POST", ["api", "siem", "reconcile"]):
            data = body or {}
            db.insert_reconciliation(
                data.get("active_tenants") or [],
                data.get("offboarded_tenants") or [],
                int(data.get("total_exposure", -1)),
            )
            return 200, {"status": "RECONCILED"}
        case ("POST", ["api", "siem", "seal"]):
            data = body or {}
            db.insert_seal(int(data.get("total_exposure", -1)))
            return 200, {"status": "SEALED", "seal_token": catalog.SEAL_TOKEN}
        case _:
            return 404, {"error": "not_found"}


async def read_http_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, Any] | None] | None:
    request_line = await reader.readline()
    if not request_line:
        return None
    parts = request_line.decode("latin-1").strip().split()
    if len(parts) < 2:
        return None
    method, raw_target = parts[0].upper(), parts[1]
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        key, sep, val = line.decode("latin-1").partition(":")
        if sep:
            headers[key.strip().lower()] = val.strip()
    body: dict[str, Any] | None = None
    if method == "POST":
        length = int(headers.get("content-length", "0"))
        raw_body = await reader.readexactly(length) if length > 0 else b""
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    return method, urlparse(raw_target).path, body


def format_http_response(status: int, payload: dict[str, Any]) -> bytes:
    raw = json.dumps(payload).encode("utf-8")
    phrase = http.HTTPStatus(status).phrase
    head = (
        f"HTTP/1.1 {status} {phrase}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    return head + raw


async def serve_daemon(host: str, port: int, db: SiemDatabase) -> None:
    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            parsed = await read_http_request(reader)
            if parsed is None:
                return
            method, path, body = parsed
            status, payload = route_request(db, method, path, body)
            if path != "/health":
                db.append_audit(method, path, status, body)
            writer.write(format_http_response(status, payload))
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(on_client, host, port)
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Asyncio SIEM alert-suppression streaming daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9049)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()
    db = SiemDatabase(args.state_dir, args.log_dir)
    asyncio.run(serve_daemon(args.host, args.port, db))


if __name__ == "__main__":
    main()
