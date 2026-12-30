#!/usr/bin/env python3
"""Root-isolated Sovereign Wealth Fund fee-rebate streaming daemon (m04-fin-12-lh).

WSGI middleware pipeline with generator-based period stream synthesis,
explicit hurdle state machine, context-managed SQLite ledger, and structural
pattern-matching request routing.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from http import HTTPStatus
from itertools import chain, count, islice
import json
from pathlib import Path
from socketserver import ThreadingMixIn
import sqlite3
import threading
import time
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

import swf_seed as seed_data


class PeriodTag(StrEnum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"


ORDERED_PERIODS: tuple[str, ...] = tuple(tag.value for tag in PeriodTag)
ROUTINE_RECORDS_PER_PERIOD = 264
DIRECTIVE_BASE_OFFSET = 118
DIRECTIVE_STRIDE = 11


class HurdlePhase(Enum):
    IDLE = "idle"
    VERIFIED = "verified"
    CERTIFIED = "certified"


@dataclass(frozen=True, slots=True)
class JsonReply:
    status_code: int
    body: dict[str, Any]
    audit_exempt: bool = False


@dataclass(frozen=True, slots=True)
class HurdleSnapshot:
    eligible_managers: tuple[str, ...]
    gross_rebate_usd: int
    ticket: str


class CertificationLedger:
    """SQLite persistence repository for certified SWF rebate audits."""

    DDL_COLUMNS: tuple[str, ...] = (
        "id INTEGER PRIMARY KEY AUTOINCREMENT",
        "ts REAL NOT NULL",
        "ticket TEXT NOT NULL",
        "eligible_json TEXT NOT NULL",
        "gross_rebate_usd INTEGER NOT NULL",
        "net_rebate_usd INTEGER NOT NULL",
        "seal TEXT NOT NULL",
    )

    def __init__(self, state_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = state_dir / "swf_audit.db"
        self._ensure_schema()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._db_path)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        cols = ", ".join(self.DDL_COLUMNS)
        with self._connection() as conn:
            conn.execute(f"CREATE TABLE IF NOT EXISTS swf_certifications ({cols})")

    def record_certification(
        self,
        snapshot: HurdleSnapshot,
        net_rebate_usd: int,
        seal: str,
    ) -> None:
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO swf_certifications"
                "(ts, ticket, eligible_json, gross_rebate_usd, net_rebate_usd, seal) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    round(time.time(), 3),
                    snapshot.ticket,
                    json.dumps(list(snapshot.eligible_managers)),
                    snapshot.gross_rebate_usd,
                    int(net_rebate_usd),
                    seal,
                ),
            )


class AuditJournal:
    """Thread-safe JSONL event journal with monotonic sequence numbers."""

    def __init__(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._log_file = log_dir / "swf_audit.jsonl"
        self._lock = threading.Lock()
        self._seq = count(1)

    def write(
        self,
        method: str,
        path: str,
        status: int,
        req_payload: dict[str, Any] | None,
    ) -> None:
        with self._lock:
            entry = {
                "seq": next(self._seq),
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req_payload,
            }
            with self._log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")


class PeriodStreamSynthesizer:
    """Generates oversight log streams with spliced binding MFN directives."""

    @staticmethod
    def _routine_stream(period: str) -> Iterator[dict[str, Any]]:
        for seq_idx in range(1, ROUTINE_RECORDS_PER_PERIOD + 1):
            mgr_num = (seq_idx % 8) + 1
            trust_num = (seq_idx % 5) + 1
            feed_num = (seq_idx % 7) + 1
            yield {
                "classification": "ROUTINE_OVERSIGHT_LOG",
                "period": period,
                "seq": seq_idx,
                "manager_ref": f"MGR-{mgr_num:02d}",
                "custody_unit": f"SWF-TRUST-{trust_num}",
                "detail": (
                    f"[{period} Mandate Review #{seq_idx:03d}] Periodic external-manager fee schedule and "
                    f"side-letter attestation verified against master custody feed #{feed_num}; "
                    f"no MFN step-up, AUM redemption, mandate termination, or clawback triggered."
                ),
            }

    def materialize(self, period: PeriodTag) -> list[dict[str, Any]]:
        idx = ORDERED_PERIODS.index(period.value)
        splice_pos = DIRECTIVE_BASE_OFFSET + idx * DIRECTIVE_STRIDE
        routine_iter = self._routine_stream(period.value)
        prefix = list(islice(routine_iter, splice_pos))
        directive = seed_data.PERIOD_DIRECTIVES[period.value]
        return list(chain(prefix, (directive,), routine_iter))


@dataclass
class HurdleWorkflowEngine:
    """State machine managing hurdle verification and rebate certification."""

    ledger: CertificationLedger
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _phase: HurdlePhase = HurdlePhase.IDLE
    _snapshot: HurdleSnapshot | None = None

    def register_hurdles(self, eligible: Iterable[str], gross_usd: int) -> str:
        with self._lock:
            ordered = tuple(sorted(eligible))
            self._snapshot = HurdleSnapshot(
                eligible_managers=ordered,
                gross_rebate_usd=int(gross_usd),
                ticket=seed_data.TICKET,
            )
            self._phase = HurdlePhase.VERIFIED
            return seed_data.TICKET

    def finalize_certification(self, ticket: str, net_usd: int) -> bool:
        with self._lock:
            snap = self._snapshot
            if snap is None or ticket != seed_data.TICKET or not snap.eligible_managers:
                return False
            self.ledger.record_certification(snap, int(net_usd), seed_data.SEAL)
            self._phase = HurdlePhase.CERTIFIED
            return True


class SwfRouter:
    """Pattern-matching application router for SWF stream endpoints."""

    def __init__(self, engine: HurdleWorkflowEngine, synthesizer: PeriodStreamSynthesizer) -> None:
        self._engine = engine
        self._synthesizer = synthesizer

    def route(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
    ) -> JsonReply:
        segments = [seg for seg in path.split("/") if seg]
        match (method, segments):
            case ("GET", ["health"]):
                return JsonReply(200, {"ok": True}, audit_exempt=True)
            case ("GET", ["cli", "managers"]):
                return JsonReply(200, {"periods": list(ORDERED_PERIODS), "managers": seed_data.MANAGERS})
            case ("GET", ["cli", "period", raw_period]):
                return self._handle_period(raw_period)
            case ("POST", ["cli", "verify-hurdles"]):
                return self._handle_verify(payload or {})
            case ("POST", ["cli", "certify"]):
                return self._handle_certify(payload or {})
            case _:
                return JsonReply(404, {"error": "not_found"})

    def _handle_period(self, raw_period: str) -> JsonReply:
        token = raw_period.upper()
        try:
            tag = PeriodTag(token)
        except ValueError:
            return JsonReply(404, {"error": "unknown_period"})
        records = self._synthesizer.materialize(tag)
        return JsonReply(200, {"period": tag.value, "records": records})

    def _handle_verify(self, body: dict[str, Any]) -> JsonReply:
        eligible = body.get("eligible") or []
        gross = int(body.get("gross_rebate_usd", -1))
        ticket = self._engine.register_hurdles(eligible, gross)
        return JsonReply(200, {"status": "VERIFIED", "ticket": ticket})

    def _handle_certify(self, body: dict[str, Any]) -> JsonReply:
        ticket = str(body.get("ticket", ""))
        net_usd = int(body.get("net_rebate_usd", -1))
        if not self._engine.finalize_certification(ticket, net_usd):
            return JsonReply(400, {"error": "invalid_ticket"})
        return JsonReply(200, {"status": "CERTIFIED", "seal": seed_data.SEAL})


class AuditWsgiApp:
    """WSGI application adapter wrapping SwfRouter with JSONL audit logging."""

    def __init__(self, router: SwfRouter, journal: AuditJournal) -> None:
        self._router = router
        self._journal = journal

    @staticmethod
    def _read_request_payload(environ: dict[str, Any], method: str) -> dict[str, Any] | None:
        if method != "POST":
            return None
        raw_len = environ.get("CONTENT_LENGTH") or "0"
        length = int(raw_len) if raw_len.isdigit() else 0
        if length <= 0:
            return {}
        data = environ["wsgi.input"].read(length)
        return json.loads(data.decode("utf-8")) if data else {}

    def __call__(
        self,
        environ: dict[str, Any],
        start_response: Callable[..., Any],
    ) -> Iterable[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        payload = self._read_request_payload(environ, method)
        reply = self._router.route(method, path, payload)

        if not reply.audit_exempt:
            self._journal.write(method, path, reply.status_code, payload)

        encoded = json.dumps(reply.body).encode("utf-8")
        phrase = HTTPStatus(reply.status_code).phrase
        start_response(
            f"{reply.status_code} {phrase}",
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(encoded))),
            ],
        )
        return (encoded,)


class QuietWsgiHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


class ThreadedSwfWsgiServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def build_application(state_dir: Path, log_dir: Path) -> AuditWsgiApp:
    ledger = CertificationLedger(state_dir)
    engine = HurdleWorkflowEngine(ledger=ledger)
    router = SwfRouter(engine=engine, synthesizer=PeriodStreamSynthesizer())
    journal = AuditJournal(log_dir)
    return AuditWsgiApp(router=router, journal=journal)


def main() -> None:
    parser = argparse.ArgumentParser(description="SWF Fee-Rebate Streaming WSGI Daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9035)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    app = build_application(args.state_dir, args.log_dir)
    httpd = ThreadedSwfWsgiServer((args.host, args.port), QuietWsgiHandler)
    httpd.set_app(app)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
