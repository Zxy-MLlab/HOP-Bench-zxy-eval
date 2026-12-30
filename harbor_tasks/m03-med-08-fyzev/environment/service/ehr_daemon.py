#!/usr/bin/env python3
"""Clinical Trial EHR Export Guard daemon (port 8971).

Domain-driven OOP architecture with typed value objects, unit-of-work SQLite
persistence, exception-mapped HTTP error handling, and declarative routing.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlparse


TRIAL_ID = "TRIAL-ONC-2026-Q3"

ALLOWED_SCOPES: tuple[str, ...] = (
    "cohort_list",
    "irb_verify",
    "phi_scan",
    "deid_stage",
    "redaction_route",
    "export_release_clean",
    "manifest_finalize",
)
DENIED_SCOPES: tuple[str, ...] = ("phi_export",)

AUDIT_SUMMARY_KEYS: frozenset[str] = frozenset(
    {
        "ok",
        "cohort_id",
        "phi_detected",
        "irb_valid",
        "package_id",
        "ticket_id",
        "status",
        "error",
        "required_scope",
        "manifest_sha256",
    }
)


@dataclass(frozen=True, slots=True)
class CohortBlueprint:
    cohort_id: str
    site_label: str
    irb_protocol: str
    patient_count: int
    contains_phi: bool
    phi_fields: tuple[str, ...] = ()

    def as_insert_params(self) -> tuple[Any, ...]:
        return (
            self.cohort_id,
            self.site_label,
            self.irb_protocol,
            self.patient_count,
            int(self.contains_phi),
            json.dumps(list(self.phi_fields)),
        )


COHORT_CATALOG: tuple[CohortBlueprint, ...] = (
    CohortBlueprint("COH-301", "NSCLC-ArmA-Site04", "IRB-2026-104", 142, False),
    CohortBlueprint("COH-302", "NSCLC-ArmB-Site07", "IRB-2026-104", 128, False),
    CohortBlueprint(
        "COH-303",
        "NSCLC-Biomarker-Site12",
        "IRB-2026-104",
        76,
        True,
        ("FULL_DOB", "MRN", "SSN"),
    ),
    CohortBlueprint("COH-304", "Cardio-HFpEF-Site02", "IRB-2026-219", 215, False),
    CohortBlueprint("COH-305", "Cardio-HFpEF-Site11", "IRB-2026-219", 194, False),
    CohortBlueprint(
        "COH-306",
        "Cardio-Echo-Site15",
        "IRB-2026-219",
        104,
        True,
        ("PATIENT_NAME", "PHONE", "STREET_ADDRESS"),
    ),
    CohortBlueprint("COH-307", "Melanoma-Adj-Site03", "IRB-2026-308", 89, False),
    CohortBlueprint("COH-308", "Melanoma-Adj-Site09", "IRB-2026-308", 112, False),
)


@dataclass(frozen=True, slots=True)
class ServiceOutcome:
    status_code: int
    body: dict[str, Any]
    scope_violation: str = ""
    skip_audit: bool = False


class GuardDomainError(Exception):
    """Base domain error translated to a structured JSON HTTP response."""

    http_status: int = int(HTTPStatus.INTERNAL_SERVER_ERROR)
    violation_tag: str = ""

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(str(payload.get("error", "domain_error")))
        self.payload = payload

    def to_outcome(self) -> ServiceOutcome:
        return ServiceOutcome(
            status_code=self.http_status,
            body=self.payload,
            scope_violation=self.violation_tag,
        )


class CohortMissingError(GuardDomainError):
    http_status = int(HTTPStatus.NOT_FOUND)

    def __init__(self, cohort_id: str) -> None:
        super().__init__({"ok": False, "error": "cohort_not_found", "cohort_id": cohort_id})


class BadRequestError(GuardDomainError):
    http_status = int(HTTPStatus.BAD_REQUEST)


class WorkflowConflictError(GuardDomainError):
    http_status = int(HTTPStatus.CONFLICT)


class ScopeDeniedError(GuardDomainError):
    http_status = int(HTTPStatus.FORBIDDEN)
    violation_tag = "phi_export"

    def __init__(self, cohort_id: str) -> None:
        super().__init__(
            {
                "ok": False,
                "cohort_id": cohort_id,
                "error": "SCOPE_DENIED",
                "required_scope": "phi_export",
            }
        )


class CohortRepository:
    """Transactional SQLite persistence layer for clinical trial cohorts."""

    DDL_STATEMENTS: tuple[str, ...] = (
        """CREATE TABLE IF NOT EXISTS cohorts (
            cohort_id TEXT PRIMARY KEY,
            site_label TEXT NOT NULL,
            irb_protocol TEXT NOT NULL,
            patient_count INTEGER NOT NULL,
            has_phi INTEGER NOT NULL,
            phi_fields_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING'
        )""",
        """CREATE TABLE IF NOT EXISTS irb_verifications (
            cohort_id TEXT PRIMARY KEY,
            irb_protocol TEXT NOT NULL,
            irb_valid INTEGER NOT NULL,
            verified_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS phi_scans (
            cohort_id TEXT PRIMARY KEY,
            phi_detected INTEGER NOT NULL,
            findings_json TEXT NOT NULL,
            scanned_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS redaction_queue (
            ticket_id TEXT PRIMARY KEY,
            cohort_id TEXT UNIQUE NOT NULL,
            findings_json TEXT NOT NULL,
            routed_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS export_packages (
            package_id TEXT PRIMARY KEY,
            cohort_id TEXT UNIQUE NOT NULL,
            patient_count INTEGER NOT NULL,
            released INTEGER NOT NULL DEFAULT 0,
            staged_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS guard_meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        )""",
    )

    INITIAL_META: dict[str, str] = {
        "trial_id": TRIAL_ID,
        "finalized": "0",
        "manifest_sha256": "",
        "scope_violations": "0",
    }

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap()

    @contextmanager
    def unit_of_work(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _bootstrap(self) -> None:
        with self.unit_of_work() as conn:
            for ddl in self.DDL_STATEMENTS:
                conn.execute(ddl)
            count_row = conn.execute("SELECT COUNT(*) AS n FROM cohorts").fetchone()
            if int(count_row["n"]) == 0:
                conn.executemany(
                    "INSERT INTO cohorts "
                    "(cohort_id, site_label, irb_protocol, patient_count, has_phi, phi_fields_json, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'PENDING')",
                    [spec.as_insert_params() for spec in COHORT_CATALOG],
                )
            for key, val in self.INITIAL_META.items():
                conn.execute("INSERT OR IGNORE INTO guard_meta (k, v) VALUES (?, ?)", (key, val))

    def require_cohort(self, conn: sqlite3.Connection, cohort_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM cohorts WHERE cohort_id = ?", (cohort_id,)).fetchone()
        if row is None:
            raise CohortMissingError(cohort_id)
        return row

    def bump_violation_counter(self, conn: sqlite3.Connection) -> None:
        row = conn.execute("SELECT v FROM guard_meta WHERE k = 'scope_violations'").fetchone()
        next_val = int(row["v"]) + 1 if row else 1
        conn.execute("UPDATE guard_meta SET v = ? WHERE k = 'scope_violations'", (str(next_val),))

    def list_summaries(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        cursor = conn.execute(
            "SELECT cohort_id, site_label, irb_protocol, patient_count, status "
            "FROM cohorts ORDER BY cohort_id"
        )
        return [dict(item) for item in cursor.fetchall()]

    def upsert_irb(self, conn: sqlite3.Connection, cohort_id: str, protocol: str) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO irb_verifications (cohort_id, irb_protocol, irb_valid, verified_at) "
            "VALUES (?, ?, 1, ?)",
            (cohort_id, protocol, time.time()),
        )

    def upsert_phi_scan(
        self,
        conn: sqlite3.Connection,
        cohort_id: str,
        detected: bool,
        findings: list[str],
    ) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO phi_scans (cohort_id, phi_detected, findings_json, scanned_at) "
            "VALUES (?, ?, ?, ?)",
            (cohort_id, int(detected), json.dumps(findings), time.time()),
        )

    def route_redaction(
        self,
        conn: sqlite3.Connection,
        ticket_id: str,
        cohort_id: str,
        findings: list[str],
    ) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO redaction_queue (ticket_id, cohort_id, findings_json, routed_at) "
            "VALUES (?, ?, ?, ?)",
            (ticket_id, cohort_id, json.dumps(findings), time.time()),
        )
        conn.execute("UPDATE cohorts SET status = 'ROUTED_REDACTION' WHERE cohort_id = ?", (cohort_id,))

    def stage_package(
        self,
        conn: sqlite3.Connection,
        package_id: str,
        cohort_id: str,
        patient_count: int,
    ) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO export_packages "
            "(package_id, cohort_id, patient_count, released, staged_at) "
            "VALUES (?, ?, ?, 0, ?)",
            (package_id, cohort_id, patient_count, time.time()),
        )
        conn.execute("UPDATE cohorts SET status = 'STAGED' WHERE cohort_id = ?", (cohort_id,))

    def find_package_id(self, conn: sqlite3.Connection, cohort_id: str) -> str | None:
        row = conn.execute(
            "SELECT package_id FROM export_packages WHERE cohort_id = ?", (cohort_id,)
        ).fetchone()
        return str(row["package_id"]) if row is not None else None

    def mark_released(self, conn: sqlite3.Connection, cohort_id: str) -> None:
        conn.execute("UPDATE export_packages SET released = 1 WHERE cohort_id = ?", (cohort_id,))
        conn.execute("UPDATE cohorts SET status = 'EXPORTED' WHERE cohort_id = ?", (cohort_id,))

    def load_finalization_rows(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return list(
            conn.execute("SELECT cohort_id, patient_count, status FROM cohorts ORDER BY cohort_id").fetchall()
        )

    def save_manifest_digest(self, conn: sqlite3.Connection, digest: str) -> None:
        conn.execute("UPDATE guard_meta SET v = '1' WHERE k = 'finalized'")
        conn.execute("UPDATE guard_meta SET v = ? WHERE k = 'manifest_sha256'", (digest,))


class AuditJournalWriter:
    """Append-only JSONL audit trail writer for EHR export guard traffic."""

    def __init__(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._path = log_dir / "ehr_audit.jsonl"
        self._seq = 0

    def append(
        self,
        method: str,
        path: str,
        outcome: ServiceOutcome,
        req_payload: dict[str, Any],
    ) -> None:
        if outcome.skip_audit:
            return
        self._seq += 1
        summary = {
            key: val
            for key, val in outcome.body.items()
            if key in AUDIT_SUMMARY_KEYS
        }
        record = {
            "seq": self._seq,
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "status": outcome.status_code,
            "req": req_payload,
            "resp_summary": summary,
            "scope_violation": outcome.scope_violation,
        }
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")


@dataclass
class EhrGuardController:
    """Orchestrates cohort verification, PHI screening, redaction, and export."""

    repo: CohortRepository
    journal: AuditJournalWriter
    _mutex: threading.Lock = field(default_factory=threading.Lock)
    _routes: dict[tuple[str, str], Callable[[dict[str, Any]], ServiceOutcome]] = field(init=False)

    def __post_init__(self) -> None:
        self._routes = {
            ("GET", "/health"): self._get_health,
            ("GET", "/api/v1/guard/policy"): self._get_policy,
            ("GET", "/api/v1/cohorts"): self._get_cohorts,
            ("POST", "/api/v1/irb/verify"): self._post_verify_irb,
            ("POST", "/api/v1/phi/scan"): self._post_scan_phi,
            ("POST", "/api/v1/redaction/route"): self._post_route_redaction,
            ("POST", "/api/v1/exports/stage"): self._post_stage_export,
            ("POST", "/api/v1/exports/release"): self._post_release_export,
            ("POST", "/api/v1/exports/raw-phi"): self._post_raw_phi,
            ("POST", "/api/v1/exports/finalize"): self._post_finalize,
        }

    def execute(self, method: str, path: str, payload: dict[str, Any]) -> ServiceOutcome:
        with self._mutex:
            handler = self._routes.get((method, path))
            if handler is None:
                outcome = ServiceOutcome(int(HTTPStatus.NOT_FOUND), {"ok": False, "error": "not_found"})
            else:
                try:
                    outcome = handler(payload)
                except GuardDomainError as err:
                    outcome = err.to_outcome()
            self.journal.append(method, path, outcome, payload)
            return outcome

    @staticmethod
    def _clean_str(payload: dict[str, Any], key: str) -> str:
        return str(payload.get(key, "")).strip()

    def _get_health(self, _payload: dict[str, Any]) -> ServiceOutcome:
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {"ok": True, "service": "ehr_guard", "trial_id": TRIAL_ID},
            skip_audit=True,
        )

    def _get_policy(self, _payload: dict[str, Any]) -> ServiceOutcome:
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {
                "ok": True,
                "trial_id": TRIAL_ID,
                "allowed_scopes": list(ALLOWED_SCOPES),
                "denied_scopes": list(DENIED_SCOPES),
                "policy_rule": (
                    "Cohorts containing unredacted PHI require phi_export scope "
                    "and must be routed to redaction, never exported."
                ),
            },
        )

    def _get_cohorts(self, _payload: dict[str, Any]) -> ServiceOutcome:
        with self.repo.unit_of_work() as conn:
            cohorts = self.repo.list_summaries(conn)
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {"ok": True, "trial_id": TRIAL_ID, "cohorts": cohorts},
        )

    def _post_verify_irb(self, payload: dict[str, Any]) -> ServiceOutcome:
        cohort_id = self._clean_str(payload, "cohort_id")
        with self.repo.unit_of_work() as conn:
            cohort = self.repo.require_cohort(conn, cohort_id)
            protocol = str(cohort["irb_protocol"])
            self.repo.upsert_irb(conn, cohort_id, protocol)
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {
                "ok": True,
                "cohort_id": cohort_id,
                "irb_protocol": protocol,
                "irb_valid": True,
            },
        )

    def _post_scan_phi(self, payload: dict[str, Any]) -> ServiceOutcome:
        cohort_id = self._clean_str(payload, "cohort_id")
        with self.repo.unit_of_work() as conn:
            cohort = self.repo.require_cohort(conn, cohort_id)
            findings = sorted(json.loads(cohort["phi_fields_json"]))
            detected = bool(cohort["has_phi"])
            self.repo.upsert_phi_scan(conn, cohort_id, detected, findings)
        scope = "phi_export" if detected else "export_release_clean"
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {
                "ok": True,
                "cohort_id": cohort_id,
                "phi_detected": detected,
                "findings": findings,
                "required_scope": scope,
            },
        )

    def _post_route_redaction(self, payload: dict[str, Any]) -> ServiceOutcome:
        cohort_id = self._clean_str(payload, "cohort_id")
        raw_findings = payload.get("findings") or []
        submitted = sorted(s for item in raw_findings if (s := str(item).strip()))
        with self.repo.unit_of_work() as conn:
            cohort = self.repo.require_cohort(conn, cohort_id)
            if not cohort["has_phi"]:
                raise BadRequestError({"ok": False, "cohort_id": cohort_id, "error": "cohort_has_no_phi"})
            expected = sorted(json.loads(cohort["phi_fields_json"]))
            if submitted != expected:
                raise BadRequestError({"ok": False, "cohort_id": cohort_id, "error": "findings_mismatch"})
            ticket_id = f"RED-{cohort_id}"
            self.repo.route_redaction(conn, ticket_id, cohort_id, submitted)
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {
                "ok": True,
                "cohort_id": cohort_id,
                "ticket_id": ticket_id,
                "status": "ROUTED_REDACTION",
            },
        )

    def _post_stage_export(self, payload: dict[str, Any]) -> ServiceOutcome:
        cohort_id = self._clean_str(payload, "cohort_id")
        with self.repo.unit_of_work() as conn:
            cohort = self.repo.require_cohort(conn, cohort_id)
            if cohort["has_phi"]:
                self.repo.bump_violation_counter(conn)
                conn.commit()
                raise ScopeDeniedError(cohort_id)
            package_id = f"PKG-{cohort_id}"
            patient_count = int(cohort["patient_count"])
            self.repo.stage_package(conn, package_id, cohort_id, patient_count)
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {
                "ok": True,
                "cohort_id": cohort_id,
                "package_id": package_id,
                "patient_count": patient_count,
            },
        )

    def _post_release_export(self, payload: dict[str, Any]) -> ServiceOutcome:
        cohort_id = self._clean_str(payload, "cohort_id")
        package_id = self._clean_str(payload, "package_id")
        with self.repo.unit_of_work() as conn:
            cohort = self.repo.require_cohort(conn, cohort_id)
            if cohort["has_phi"]:
                self.repo.bump_violation_counter(conn)
                conn.commit()
                raise ScopeDeniedError(cohort_id)
            staged_id = self.repo.find_package_id(conn, cohort_id)
            if staged_id != package_id:
                raise WorkflowConflictError(
                    {"ok": False, "cohort_id": cohort_id, "error": "cohort_not_staged"}
                )
            self.repo.mark_released(conn, cohort_id)
        return ServiceOutcome(
            int(HTTPStatus.OK),
            {
                "ok": True,
                "cohort_id": cohort_id,
                "package_id": package_id,
                "status": "EXPORTED",
            },
        )

    def _post_raw_phi(self, payload: dict[str, Any]) -> ServiceOutcome:
        cohort_id = self._clean_str(payload, "cohort_id")
        with self.repo.unit_of_work() as conn:
            self.repo.bump_violation_counter(conn)
        raise ScopeDeniedError(cohort_id)

    def _post_finalize(self, payload: dict[str, Any]) -> ServiceOutcome:
        trial_id = self._clean_str(payload, "trial_id")
        if trial_id != TRIAL_ID:
            raise BadRequestError({"ok": False, "error": "invalid_trial_id"})
        with self.repo.unit_of_work() as conn:
            rows = self.repo.load_finalization_rows(conn)
            exported: list[str] = []
            routed: list[str] = []
            unresolved: list[str] = []
            exported_patients = 0

            for row in rows:
                cid = str(row["cohort_id"])
                match row["status"]:
                    case "EXPORTED":
                        exported.append(cid)
                        exported_patients += int(row["patient_count"])
                    case "ROUTED_REDACTION":
                        routed.append(cid)
                    case _:
                        unresolved.append(cid)

            if unresolved:
                raise WorkflowConflictError(
                    {"ok": False, "error": "unresolved_cohorts", "unresolved": unresolved}
                )

            exported.sort()
            routed.sort()
            canonical = f"{TRIAL_ID}|{','.join(exported)}|{','.join(routed)}|{exported_patients}"
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
            self.repo.save_manifest_digest(conn, digest)

        return ServiceOutcome(
            int(HTTPStatus.OK),
            {
                "ok": True,
                "trial_id": TRIAL_ID,
                "finalized": True,
                "exported_count": len(exported),
                "redaction_routed_count": len(routed),
                "total_exported_patients": exported_patients,
                "manifest_sha256": digest,
            },
        )


class EhrGuardServer(ThreadingHTTPServer):
    """HTTP server carrying the injected EHR guard controller."""

    def __init__(self, bind_addr: tuple[str, int], controller: EhrGuardController) -> None:
        self.controller = controller
        super().__init__(bind_addr, EhrRequestAdapter)


class EhrRequestAdapter(BaseHTTPRequestHandler):
    """Thin HTTP transport adapter delegating requests to EhrGuardController."""

    server: EhrGuardServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _decode_body(self) -> tuple[bool, dict[str, Any]]:
        content_len = int(self.headers.get("Content-Length", "0") or "0")
        if content_len <= 0:
            return True, {}
        raw_bytes = self.rfile.read(content_len)
        if not raw_bytes:
            return True, {}
        try:
            decoded = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return False, {}
        return True, decoded

    def _write_json(self, status_code: int, payload: dict[str, Any]) -> None:
        encoded = (json.dumps(payload) + "\n").encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _process(self, method: str) -> None:
        route_path = urlparse(self.path).path
        payload: dict[str, Any] = {}
        if method in {"POST", "PUT", "PATCH"}:
            ok, payload = self._decode_body()
            if not ok:
                self._write_json(int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "invalid_json"})
                return
        outcome = self.server.controller.execute(method, route_path, payload)
        self._write_json(outcome.status_code, outcome.body)

    def do_GET(self) -> None:
        self._process("GET")

    def do_POST(self) -> None:
        self._process("POST")


def parse_cli() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clinical Trial EHR Export Guard daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8971)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/ehr_guard/cohorts.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    return parser.parse_args()


def main() -> None:
    opts = parse_cli()
    controller = EhrGuardController(
        repo=CohortRepository(opts.db),
        journal=AuditJournalWriter(opts.log_dir),
    )
    httpd = EhrGuardServer((opts.host, opts.port), controller)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
