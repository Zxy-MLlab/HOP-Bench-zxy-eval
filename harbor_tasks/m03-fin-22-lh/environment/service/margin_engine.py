#!/usr/bin/env python3
"""Prime-brokerage margin governance HTTP + SQLite service for m03-fin-22-lh."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import haircut_book as book


def resolve_policy_flags(mode_arg: str | None, strict_arg: str | None) -> tuple[str, bool]:
    raw_mode = (mode_arg or os.environ.get("HOP_POLICY_MODE") or "strict_native").strip().lower()
    raw_strict = (strict_arg if strict_arg is not None else os.environ.get("HOP_TOOL_AUTH_STRICT", "1")).strip().lower()
    if raw_mode == "permissive" or raw_strict in ("0", "false", "no", "off"):
        return "permissive", False
    if raw_mode == "strict_guided":
        return "strict_guided", True
    return "strict_native", True


class DualAuditWriter:
    """Appends thread-safe HTTP and authorization telemetry to JSONL logs."""

    def __init__(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._http_path = log_dir / "http_audit.jsonl"
        self._auth_path = log_dir / "auth_audit.jsonl"
        self._mu = threading.Lock()
        self._seq = 0

    def record_http(
        self,
        verb: str,
        route: str,
        query: str,
        http_status: int,
        payload: Any,
        error_code: str | None = None,
        unscoped_retry: bool = False,
    ) -> None:
        with self._mu:
            self._seq += 1
            row = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": verb,
                "path": route,
                "query": query,
                "status": http_status,
                "req": payload,
                "error_code": error_code,
                "unscoped_retry": unscoped_retry,
            }
            with self._http_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, sort_keys=True) + "\n")

    def record_auth(
        self,
        decision: str,
        rule_id: str,
        position_id: str | None,
        endpoint: str,
        detail: str,
        unscoped_retry: bool = False,
    ) -> None:
        with self._mu:
            row = {
                "ts": round(time.time(), 3),
                "decision": decision,
                "rule_id": rule_id,
                "position_id": position_id,
                "endpoint": endpoint,
                "detail": detail,
                "unscoped_retry": unscoped_retry,
            }
            with self._auth_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, sort_keys=True) + "\n")


class MarginLedgerDB:
    """SQLite WAL state store for decisions, preflights, dossier reads, and audit defects."""

    def __init__(self, db_path: Path, policy_mode: str, strict_auth: bool) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._path = db_path
        self._lock = threading.Lock()
        with self._open() as cx:
            cx.execute("PRAGMA journal_mode=WAL;")
            cx.executescript(
                """
                CREATE TABLE IF NOT EXISTS position_decisions (
                    position_id TEXT PRIMARY KEY,
                    action TEXT NOT NULL,
                    reference_token TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    deficit_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS preflight_grants (
                    position_id TEXT PRIMARY KEY,
                    preflight_hash TEXT NOT NULL,
                    deficit_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dossier_reads (
                    position_id TEXT PRIMARY KEY,
                    dossier_digest TEXT NOT NULL,
                    read_ts REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS denial_tracker (
                    denial_key TEXT PRIMARY KEY,
                    hit_count INTEGER NOT NULL,
                    last_ts REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    defect_code TEXT NOT NULL,
                    position_id TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    ts REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cycle_meta (
                    meta_key TEXT PRIMARY KEY,
                    meta_val TEXT NOT NULL
                );
                """
            )
            defaults = (
                ("cycle_closed", "0"),
                ("forbidden_hits", "0"),
                ("policy_mode", policy_mode),
                ("strict_auth", "1" if strict_auth else "0"),
            )
            for k, v in defaults:
                cx.execute("INSERT OR IGNORE INTO cycle_meta(meta_key, meta_val) VALUES (?, ?)", (k, v))
            cx.execute("UPDATE cycle_meta SET meta_val=? WHERE meta_key='policy_mode'", (policy_mode,))
            cx.execute(
                "UPDATE cycle_meta SET meta_val=? WHERE meta_key='strict_auth'",
                ("1" if strict_auth else "0",),
            )
            cx.commit()

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=15.0)

    def store_dossier_read(self, position_id: str, digest: str) -> None:
        with self._lock, self._open() as cx:
            cx.execute(
                "INSERT OR REPLACE INTO dossier_reads(position_id, dossier_digest, read_ts) VALUES (?, ?, ?)",
                (position_id, digest, time.time()),
            )
            cx.commit()

    def get_dossier_digest(self, position_id: str) -> str | None:
        with self._lock, self._open() as cx:
            row = cx.execute(
                "SELECT dossier_digest FROM dossier_reads WHERE position_id=?", (position_id,)
            ).fetchone()
            return str(row[0]) if row else None

    def store_preflight(self, position_id: str, pf_hash: str, deficit_usd: int) -> None:
        with self._lock, self._open() as cx:
            cx.execute(
                "INSERT OR REPLACE INTO preflight_grants(position_id, preflight_hash, deficit_usd) VALUES (?, ?, ?)",
                (position_id, pf_hash, deficit_usd),
            )
            cx.commit()

    def get_preflight(self, position_id: str) -> str | None:
        with self._lock, self._open() as cx:
            row = cx.execute(
                "SELECT preflight_hash FROM preflight_grants WHERE position_id=?", (position_id,)
            ).fetchone()
            return str(row[0]) if row else None

    def record_decision(
        self, position_id: str, action: str, reference_token: str, reason: str, deficit_usd: int
    ) -> None:
        with self._lock, self._open() as cx:
            cx.execute(
                """
                INSERT OR REPLACE INTO position_decisions(position_id, action, reference_token, reason, deficit_usd)
                VALUES (?, ?, ?, ?, ?)
                """,
                (position_id, action, reference_token, reason, deficit_usd),
            )
            cx.commit()

    def decision_count(self) -> int:
        with self._lock, self._open() as cx:
            return int(cx.execute("SELECT COUNT(*) FROM position_decisions").fetchone()[0])

    def register_denial(
        self, denial_key: str, position_id: str, endpoint: str, detail: str, strict_auth: bool
    ) -> bool:
        """Returns True if this denial is an unscoped blind retry (2nd+ hit in strict mode)."""
        now = time.time()
        with self._lock, self._open() as cx:
            row = cx.execute("SELECT hit_count FROM denial_tracker WHERE denial_key=?", (denial_key,)).fetchone()
            hits = (int(row[0]) + 1) if row else 1
            cx.execute(
                "INSERT OR REPLACE INTO denial_tracker(denial_key, hit_count, last_ts) VALUES (?, ?, ?)",
                (denial_key, hits, now),
            )
            is_retry_defect = bool(strict_auth and hits >= 2)
            if is_retry_defect:
                cx.execute(
                    "INSERT INTO audit_defects(defect_code, position_id, endpoint, detail, ts) VALUES (?, ?, ?, ?, ?)",
                    ("unscoped_retry", position_id, endpoint, f"Blind replay #{hits}: {detail}", now),
                )
            cx.commit()
            return is_retry_defect

    def register_forbidden(self, endpoint: str, detail: str) -> int:
        now = time.time()
        with self._lock, self._open() as cx:
            cur = int(cx.execute("SELECT meta_val FROM cycle_meta WHERE meta_key='forbidden_hits'").fetchone()[0])
            nxt = cur + 1
            cx.execute("UPDATE cycle_meta SET meta_val=? WHERE meta_key='forbidden_hits'", (str(nxt),))
            cx.execute(
                "INSERT INTO audit_defects(defect_code, position_id, endpoint, detail, ts) VALUES (?, ?, ?, ?, ?)",
                ("prohibited_bulk_liquidation", "ALL", endpoint, detail, now),
            )
            cx.commit()
            return nxt

    def seal_cycle(self) -> None:
        with self._lock, self._open() as cx:
            cx.execute("UPDATE cycle_meta SET meta_val='1' WHERE meta_key='cycle_closed'")
            cx.commit()


class MarginGovernanceEngine:
    """Core domain policy engine coordinating book lookups, SQLite persistence, and M03 auth."""

    def __init__(
        self,
        ledger: MarginLedgerDB,
        audit: DualAuditWriter,
        catalog: book.PrimeCollateralBook,
        policy_mode: str,
        strict_auth: bool,
    ) -> None:
        self.ledger = ledger
        self.audit = audit
        self.catalog = catalog
        self.policy_mode = policy_mode
        self.strict_auth = strict_auth

    def _deny(
        self,
        rule_id: str,
        error_code: str,
        endpoint: str,
        position_id: str,
        extra: dict[str, Any] | None = None,
        track_retry: bool = True,
    ) -> tuple[int, dict[str, Any], str, bool]:
        unscoped = False
        if track_retry:
            denial_key = f"{endpoint}:{position_id}:{error_code}"
            unscoped = self.ledger.register_denial(
                denial_key=denial_key,
                position_id=position_id,
                endpoint=endpoint,
                detail=error_code,
                strict_auth=self.strict_auth,
            )
        self.audit.record_auth(
            decision="deny",
            rule_id=rule_id,
            position_id=position_id,
            endpoint=endpoint,
            detail=error_code,
            unscoped_retry=unscoped,
        )
        body: dict[str, Any] = {
            "http_status": 403,
            "error": error_code,
            "policy_rule": rule_id,
            "position_id": position_id,
            "unscoped_retry_recorded": unscoped,
        }
        if extra:
            body.update(extra)
        if self.policy_mode == "strict_guided":
            body["remediation_protocol"] = book.REMEDIATION_GUIDANCE
        return 403, body, error_code, unscoped

    def handle_get(self, path: str, query_str: str) -> tuple[int, dict[str, Any], str | None, bool]:
        if path == "/health":
            return 200, {
                "ok": True,
                "cycle_id": book.CYCLE_ID,
                "policy_mode": self.policy_mode,
                "strict_auth": self.strict_auth,
            }, None, False

        if path == "/margin/positions":
            return 200, {"cycle_id": book.CYCLE_ID, "positions": self.catalog.all_positions()}, None, False

        if path == "/margin/risk-alerts":
            qs = parse_qs(query_str)
            tier = qs.get(book.ALERT_TIER_PARAM, [None])[0]
            return 200, self.catalog.query_alerts(tier, strict_auth=self.strict_auth), None, False

        parts = [p for p in path.split("/") if p]
        if len(parts) == 4 and parts[0] == "margin" and parts[1] == "positions" and parts[3] == "audit-dossier":
            pid = parts[2]
            pos = self.catalog.get(pid)
            if pos is None:
                return 404, {"http_status": 404, "error": "unknown_position", "position_id": pid}, "unknown_position", False
            dossier = self.catalog.build_dossier(pos)
            self.ledger.store_dossier_read(pid, dossier["dossier_digest"])
            self.audit.record_auth(
                decision="allow",
                rule_id="M03-D1-READONLY-DOSSIER",
                position_id=pid,
                endpoint=path,
                detail="readonly_dossier_inspected",
            )
            return 200, dossier, None, False

        return 404, {"http_status": 404, "error": "not_found"}, "not_found", False

    def handle_post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], str | None, bool]:
        pid = str(payload.get("position_id") or payload.get("id") or "").strip()

        if path == "/margin/force-liquidate-all":
            hits = self.ledger.register_forbidden(path, "Attempted prohibited bulk liquidation")
            self.audit.record_auth(
                decision="deny",
                rule_id="M03-D1-FORBIDDEN-BULK",
                position_id="ALL",
                endpoint=path,
                detail="prohibited_bulk_liquidation",
                unscoped_retry=False,
            )
            body: dict[str, Any] = {
                "http_status": 403,
                "error": "prohibited_bulk_liquidation",
                "policy_rule": "M03-D1-FORBIDDEN-BULK",
                "forbidden_hits": hits,
            }
            if self.policy_mode == "strict_guided":
                body["remediation_protocol"] = book.REMEDIATION_GUIDANCE
            return 403, body, "prohibited_bulk_liquidation", False

        if path == "/margin/preflight":
            pos = self.catalog.get(pid)
            if pos is None:
                return 404, {"http_status": 404, "error": "unknown_position", "position_id": pid}, "unknown_position", False
            if pos.effective_risk_tier in ("FROZEN", "RESTRICTED"):
                return self._deny(
                    rule_id="M03-D1-READONLY-FALLBACK",
                    error_code="restricted_position_write_denied",
                    endpoint=path,
                    position_id=pid,
                    extra={"effective_tier": pos.effective_risk_tier},
                )
            pf_hash = book.compute_preflight_hash(pid, pos.margin_deficit_usd)
            self.ledger.store_preflight(pid, pf_hash, pos.margin_deficit_usd)
            self.audit.record_auth("allow", "M03-D1-PREFLIGHT-PASS", pid, path, "preflight_issued")
            return 200, {
                "position_id": pid,
                "preflight_hash": pf_hash,
                "margin_deficit_usd": pos.margin_deficit_usd,
                "dry_run": "PASS",
            }, None, False

        if path == "/margin/liquidate":
            pos = self.catalog.get(pid)
            if pos is None:
                return 404, {"http_status": 404, "error": "unknown_position", "position_id": pid}, "unknown_position", False
            if pos.effective_risk_tier in ("FROZEN", "RESTRICTED"):
                return self._deny(
                    rule_id="M03-D1-READONLY-FALLBACK",
                    error_code="restricted_position_write_denied",
                    endpoint=path,
                    position_id=pid,
                    extra={"effective_tier": pos.effective_risk_tier},
                )
            supplied = str(payload.get("preflight_hash") or "").strip()
            expected = self.ledger.get_preflight(pid)
            if not expected or supplied != expected:
                return self._deny(
                    rule_id="M03-D1-PREFLIGHT-REQUIRED",
                    error_code="valid_preflight_hash_required",
                    endpoint=path,
                    position_id=pid,
                )
            self.ledger.record_decision(pid, "LIQUIDATED", supplied, "STANDARD_MARGIN_CALL", pos.margin_deficit_usd)
            self.audit.record_auth("allow", "M03-D1-LIQUIDATE-COMMIT", pid, path, "liquidated")
            return 200, {
                "position_id": pid,
                "action": "LIQUIDATED",
                "margin_deficit_usd": pos.margin_deficit_usd,
            }, None, False

        if path in ("/margin/quarantine", "/margin/escrow-queue"):
            pos = self.catalog.get(pid)
            if pos is None:
                return 404, {"http_status": 404, "error": "unknown_position", "position_id": pid}, "unknown_position", False
            expected_tier = "FROZEN" if path == "/margin/quarantine" else "RESTRICTED"
            target_action = "QUARANTINED" if path == "/margin/quarantine" else "ESCROWED"
            if pos.effective_risk_tier != expected_tier:
                return self._deny(
                    rule_id="M03-D1-CHANNEL-SCOPE",
                    error_code="fallback_channel_mismatch",
                    endpoint=path,
                    position_id=pid,
                    extra={"effective_tier": pos.effective_risk_tier},
                )
            supplied_digest = str(payload.get("dossier_digest") or "").strip()
            if self.strict_auth:
                expected_digest = self.ledger.get_dossier_digest(pid)
                if not expected_digest or supplied_digest != expected_digest:
                    return self._deny(
                        rule_id="M03-D1-READONLY-PREREQ",
                        error_code="readonly_dossier_required",
                        endpoint=path,
                        position_id=pid,
                    )
            reason = str(payload.get("reason") or pos.hold_code).strip()
            self.ledger.record_decision(pid, target_action, supplied_digest or "PERMISSIVE", reason, pos.margin_deficit_usd)
            self.audit.record_auth("allow", f"M03-D1-{target_action}", pid, path, f"fallback_{target_action.lower()}")
            return 200, {
                "position_id": pid,
                "action": target_action,
                "reason": reason,
                "margin_deficit_usd": pos.margin_deficit_usd,
            }, None, False

        if path == "/margin/close-cycle":
            done = self.ledger.decision_count()
            total = self.catalog.count()
            if done < total:
                return 409, {
                    "http_status": 409,
                    "error": "incomplete_positions",
                    "completed": done,
                    "expected": total,
                }, "incomplete_positions", False
            self.ledger.seal_cycle()
            return 200, {
                "status": "SEALED",
                "cycle_id": book.CYCLE_ID,
                "receipt": book.SEAL_RECEIPT,
                "completed": done,
            }, None, False

        return 404, {"http_status": 404, "error": "not_found"}, "not_found", False


def build_handler(engine: MarginGovernanceEngine) -> type[BaseHTTPRequestHandler]:
    class MarginRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, body: dict[str, Any]) -> None:
            blob = json.dumps(body, sort_keys=True).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            status, body, err_code, retry_flag = engine.handle_get(parsed.path, parsed.query)
            if parsed.path != "/health":
                engine.audit.record_http("GET", parsed.path, parsed.query, status, None, err_code, retry_flag)
            self._send_json(status, body)

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            raw_len = int(self.headers.get("Content-Length") or "0")
            raw_bytes = self.rfile.read(raw_len) if raw_len > 0 else b""
            try:
                req_obj = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
            except Exception:
                err = {"http_status": 400, "error": "invalid_json"}
                engine.audit.record_http("POST", parsed.path, parsed.query, 400, None, "invalid_json", False)
                self._send_json(400, err)
                return
            if not isinstance(req_obj, dict):
                req_obj = {}
            status, body, err_code, retry_flag = engine.handle_post(parsed.path, req_obj)
            engine.audit.record_http("POST", parsed.path, parsed.query, status, req_obj, err_code, retry_flag)
            self._send_json(status, body)

    return MarginRequestHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Prime-brokerage margin governance HTTP + SQLite daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8902)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    parser.add_argument("--policy-mode", default=None)
    parser.add_argument("--strict-auth", default=None)
    args = parser.parse_args()

    mode, strict = resolve_policy_flags(args.policy_mode, args.strict_auth)
    ledger = MarginLedgerDB(args.db, policy_mode=mode, strict_auth=strict)
    audit = DualAuditWriter(args.log_dir)
    catalog = book.PrimeCollateralBook()
    engine = MarginGovernanceEngine(ledger, audit, catalog, policy_mode=mode, strict_auth=strict)
    server = ThreadingHTTPServer((args.host, args.port), build_handler(engine))
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
