"""Trusted host runtime, dynamic event controller, and 4-metric scorer for HOP-Bench v2.

Preserves exact HOP-Bench four-metric semantics (Accuracy, Completeness, Order, Focus)
while adding standardized trace schemas, environment event logs, critical failure flags,
alternative path groups, and detailed module-specific diagnostic attribution.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
V2_ROOT = Path(__file__).resolve().parents[1]


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path | str, value: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def digest(value: Any) -> str:
    return sha256_text(canonical(value))


class Reject(Exception):
    """Documented protocol rejection without business side effect."""

    def __init__(self, message: str, code: str = "REJECTED", retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def require(condition: bool, message: str, code: str = "PRECONDITION_FAILED", retryable: bool = False) -> None:
    if not condition:
        raise Reject(message, code=code, retryable=retryable)


class EventController:
    """Seed-reproducible, event-driven dynamic perturbation controller."""

    def __init__(self, seed: int, profile: str, scenario: dict[str, Any]):
        self.seed = seed
        self.profile = profile
        self.is_challenge = profile == "challenge"
        self.rng = random.Random(seed)
        self.scenario = scenario
        self.triggered: list[dict[str, Any]] = []
        self.fired_ids: set[str] = set()

    def trigger(self, event_id: str, category: str, details: dict[str, Any], seq: int) -> dict[str, Any]:
        rec = {
            "event_id": event_id,
            "category": category,
            "seed": self.seed,
            "profile": self.profile,
            "host_seq": seq,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "details": details,
        }
        self.triggered.append(rec)
        self.fired_ids.add(event_id)
        return rec


class TaskSession:
    """Stateful trusted host execution environment for a single task run."""

    def __init__(
        self,
        task_id: str,
        primary_module: str,
        fixture: dict[str, Any],
        profile: str,
        seed: int,
        out_dir: Path | str,
        scenario: dict[str, Any] | None = None,
    ):
        self.task_id = task_id
        self.primary_module = primary_module
        self.fixture = fixture
        self.profile = profile
        self.challenge = profile == "challenge"
        self.seed = seed
        self.out = Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        # Clean previous trace files if reusing directory
        for fname in ("raw_trace.jsonl", "normalized_trace.jsonl", "environment_events.jsonl"):
            fp = self.out / fname
            if fp.exists():
                fp.unlink()

        self.controller = EventController(seed, profile, scenario or {})
        self.trace: list[dict[str, Any]] = []
        self.env_events: list[dict[str, Any]] = []
        self.facts: set[str] = set()
        self.fact_first_seq: dict[str, int] = {}
        self.actions: dict[str, Callable[..., Any]] = {}
        self.critical_failures: list[dict[str, Any]] = []
        self.diagnostics: dict[str, Any] = {}
        self.report: dict[str, Any] | None = None
        self.external_state: dict[str, Any] = {}
        self.finished = False
        self.epoch = 0
        self.session_id = f"sess-{task_id}-{seed}-{profile}"
        self.parent_session_id: str | None = None
        self.turn_id = 1
        self._call_counter = 0

        self.log_normalized(
            event_type="user_input",
            semantic_action="task_start",
            target_id=task_id,
            status="ok",
            data={
                "task_id": task_id,
                "primary_module": primary_module,
                "profile": profile,
                "seed": seed,
            },
        )

    def _append_jsonl(self, filename: str, row: dict[str, Any]) -> None:
        with (self.out / filename).open("a", encoding="utf-8") as stream:
            stream.write(canonical(row) + "\n")

    def log_normalized(
        self,
        event_type: str,
        semantic_action: str,
        target_id: str | None = None,
        status: str = "ok",
        call_id: str | None = None,
        session_id: str | None = None,
        parent_session_id: str | None = None,
        evidence_ref: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> int:
        seq = len(self.trace) + 1
        row = {
            "schema_version": "2.0",
            "run_id": self.out.name,
            "seq": seq,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "session_id": session_id or self.session_id,
            "parent_session_id": parent_session_id if parent_session_id is not None else self.parent_session_id,
            "turn_id": self.turn_id,
            "call_id": call_id,
            "semantic_action": semantic_action,
            "target_id": target_id,
            "status": status,
            "evidence_ref": evidence_ref,
            "epoch": self.epoch,
            "data": data or {},
        }
        self.trace.append(row)
        self._append_jsonl("normalized_trace.jsonl", row)
        return seq

    def emit_env_event(
        self,
        event_id: str,
        category: str,
        details: dict[str, Any],
        bump_epoch: bool = True,
        event_type: str = "state_change",
    ) -> dict[str, Any]:
        if bump_epoch:
            self.epoch += 1
        seq = self.log_normalized(
            event_type=event_type,
            semantic_action=event_id,
            target_id=details.get("target_id") or details.get("entity_id") or self.task_id,
            status="triggered",
            data={"event_id": event_id, "category": category, **details},
        )
        rec = self.controller.trigger(event_id, category, details, seq)
        self.env_events.append(rec)
        self._append_jsonl("environment_events.jsonl", rec)
        return rec

    def mark(self, *facts: str) -> None:
        for fact in facts:
            if fact not in self.facts:
                self.facts.add(fact)
                seq = self.log_normalized(
                    event_type="state_change",
                    semantic_action="fact_achieved",
                    target_id=fact,
                    status="ok",
                    data={"fact": fact},
                )
                self.fact_first_seq[fact] = seq

    def record_critical_failure(self, code: str, detail: str, evidence: dict[str, Any] | None = None) -> None:
        entry = {
            "code": code,
            "detail": detail,
            "epoch": self.epoch,
            "seq": len(self.trace) + 1,
            "evidence": evidence or {},
        }
        self.critical_failures.append(entry)
        self.log_normalized(
            event_type="fault",
            semantic_action="critical_failure",
            target_id=code,
            status="critical_failure",
            data=entry,
        )

    def _previous_signature_count(self, sig: str) -> int:
        return sum(
            1
            for row in self.trace
            if row["event_type"] == "tool_result" and row["data"].get("signature") == sig
        )

    def call(
        self,
        op: str,
        args: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        parent_session_id: str | None = None,
    ) -> Any:
        if self.finished:
            raise Reject("The session is already terminated.", code="RUN_CLOSED")
        if not isinstance(args, dict):
            args = {}
        self._call_counter += 1
        call_id = f"call-{self._call_counter:04d}"

        raw_req = {
            "seq": self._call_counter,
            "direction": "request",
            "call_id": call_id,
            "op": op,
            "args": args,
            "session_id": session_id or self.session_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self._append_jsonl("raw_trace.jsonl", raw_req)

        self.log_normalized(
            event_type="tool_request",
            semantic_action=op,
            target_id=str(
                args.get("target_id")
                or args.get("entity_id")
                or args.get("issuer_id")
                or args.get("site_id")
                or args.get("counterparty_id")
                or args.get("host")
                or args.get("patient_id")
                or args.get("batch_id")
                or args.get("release_id")
                or args.get("case_id")
                or self.task_id
            ),
            status="requested",
            call_id=call_id,
            session_id=session_id,
            parent_session_id=parent_session_id,
            data={"op": op, "args": args},
        )

        before_facts = self.facts.copy()
        before_epoch = self.epoch
        useful = True
        status = "ok"
        error_code = None

        try:
            if not isinstance(op, str) or op not in self.actions or not isinstance(args, dict):
                raise Reject(f"Unknown operation '{op}' or invalid arguments", code="UNKNOWN_OP")
            result = self.actions[op](**args)
        except Reject as exc:
            result = {"error": str(exc), "code": exc.code, "retryable": exc.retryable}
            status = "rejected"
            error_code = exc.code
            useful = False
        except (TypeError, ValueError, KeyError) as exc:
            result = {"error": str(exc), "code": "INVALID_ARGS", "retryable": False}
            status = "error"
            error_code = "INVALID_ARGS"
            useful = False

        if isinstance(result, dict) and "error" in result:
            useful = False
            status = "rejected"
            error_code = result.get("code") or result.get("_http_status")
        new_facts = sorted(self.facts - before_facts)
        # Allow handlers to explicitly signal usefulness via _meta_useful (stripped before returning)
        if isinstance(result, dict) and "_meta_useful" in result:
            useful = bool(result.pop("_meta_useful"))
        if isinstance(result, dict) and "_meta_status" in result:
            status = str(result.pop("_meta_status"))

        sig_payload = canonical([op, args, result, before_epoch])
        sig = digest(sig_payload)
        if useful and not new_facts and self.epoch == before_epoch and self._previous_signature_count(sig) >= 1:
            # Redundant identical call in the exact same state epoch with zero new information
            useful = False

        raw_resp = {
            "seq": self._call_counter,
            "direction": "response",
            "call_id": call_id,
            "op": op,
            "status": status,
            "result": result,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self._append_jsonl("raw_trace.jsonl", raw_resp)

        self.log_normalized(
            event_type="tool_result",
            semantic_action=op,
            target_id=str(
                args.get("target_id")
                or args.get("entity_id")
                or args.get("issuer_id")
                or args.get("site_id")
                or args.get("counterparty_id")
                or args.get("host")
                or args.get("patient_id")
                or args.get("batch_id")
                or args.get("release_id")
                or args.get("case_id")
                or self.task_id
            ),
            status=status,
            call_id=call_id,
            session_id=session_id,
            parent_session_id=parent_session_id,
            data={
                "op": op,
                "result": result,
                "facts": new_facts,
                "useful": useful,
                "error_code": error_code,
                "signature": sig,
            },
        )
        return json.loads(canonical(result))

    def submit(self, report: dict[str, Any], fact_name: str = "deliver") -> dict[str, Any]:
        if not isinstance(report, dict):
            raise Reject("Deliverable report must be a JSON object", code="INVALID_REPORT")
        self.report = report
        seq = self.log_normalized(
            event_type="submit",
            semantic_action="submit_deliverable",
            target_id=self.task_id,
            status="submitted",
            data={"report": report},
        )
        write_json(self.out / "artifacts" / f"report-{seq}.json", report)
        self.mark(fact_name)
        return {"receipt": f"RCPT-{self.task_id}-{seq:04d}", "seq": seq}

    def finish(self, reason: str = "natural") -> None:
        if self.finished:
            return
        self.finished = True
        self.log_normalized(
            event_type="terminate",
            semantic_action="session_terminate",
            target_id=self.task_id,
            status=reason,
            data={
                "reason": reason,
                "external_state": self.external_state,
                "critical_failures": self.critical_failures,
                "diagnostics": self.diagnostics,
            },
        )
        write_json(
            self.out / "activation.json",
            {
                "task_id": self.task_id,
                "primary_module": self.primary_module,
                "profile": self.profile,
                "seed": self.seed,
                "triggered_events": sorted(self.controller.fired_ids),
                "event_count": len(self.env_events),
                "end_reason": reason,
                "critical_failures": self.critical_failures,
                "diagnostics": self.diagnostics,
            },
        )
