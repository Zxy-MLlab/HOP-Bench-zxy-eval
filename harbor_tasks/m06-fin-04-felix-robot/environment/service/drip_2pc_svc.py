#!/usr/bin/env python3
"""Root-isolated WSGI Equity DRIP 2PC state-machine daemon (m06-fin-04-felix-robot)."""
from __future__ import annotations

import argparse
import enum
import http
import json
import os
import threading
import time
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

import drip_seed as seed_mod


class HolderPhase(enum.Enum):
    TAX_HOLD = "tax_hold"
    ELIGIBLE = "eligible"
    STAGED = "staged"
    ALLOCATED = "allocated"


class QuietWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


class ThreadedDripWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class FaultPolicy:
    def __init__(self, pre_account: str, post_account: str) -> None:
        self._pre_account = pre_account
        self._post_account = post_account
        self._triggered: set[str] = set()

    def maybe_pre_commit(self, account_id: str) -> tuple[int, dict[str, Any], str] | None:
        if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
            return None
        if account_id == self._pre_account and account_id not in self._triggered:
            self._triggered.add(account_id)
            return (
                503,
                {
                    "error": "transfer_agent_unavailable",
                    "fault_mode": "fault_pre_commit",
                    "committed": False,
                    "account_id": account_id,
                },
                "INJECTED_503",
            )
        return None

    def maybe_post_commit(self, account_id: str) -> tuple[int, dict[str, Any], str] | None:
        if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
            return None
        if account_id == self._post_account and account_id not in self._triggered:
            self._triggered.add(account_id)
            return (
                504,
                {
                    "error": "custodian_gateway_timeout",
                    "fault_mode": "fault_post_commit",
                    "account_id": account_id,
                },
                "INJECTED_504",
            )
        return None


class DripStateMachine:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._state_path = state_dir / "drip_state.json"
        self._audit_path = log_dir / "drip_2pc_audit.jsonl"
        self._guard = threading.RLock()
        self._seq = 0
        self._holders = {h["account_id"]: h for h in seed_mod.HOLDERS}
        self._phases: dict[str, HolderPhase] = {
            aid: (HolderPhase.ELIGIBLE if row["status"] == "ELIGIBLE" else HolderPhase.TAX_HOLD)
            for aid, row in self._holders.items()
        }
        self._allocated: dict[str, float] = {}
        self._finalized: dict[str, Any] | None = None
        self._faults = FaultPolicy(
            seed_mod.PRE_COMMIT_503_ACCOUNT,
            seed_mod.POST_COMMIT_504_ACCOUNT,
        )

    def _flush_state(self) -> None:
        staged_ids = sorted(
            aid for aid, ph in self._phases.items() if ph in (HolderPhase.STAGED, HolderPhase.ALLOCATED)
        )
        snapshot = {
            "staged": staged_ids,
            "allocated": self._allocated,
            "finalized": self._finalized,
        }
        self._state_path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")

    def write_audit(
        self,
        method: str,
        endpoint: str,
        status: int,
        req_body: dict[str, Any] | None,
        note: str,
    ) -> None:
        with self._guard:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": endpoint,
                "status": status,
                "req": req_body,
                "note": note,
            }
            with self._audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")

    def ledger_rows(self) -> list[dict[str, Any]]:
        with self._guard:
            return [{"account_id": aid, "shares": self._allocated[aid]} for aid in sorted(self._allocated)]

    def stage(self, account_id: str) -> tuple[int, dict[str, Any], str]:
        with self._guard:
            phase = self._phases.get(account_id)
            if phase is None:
                return 404, {"error": "unknown_account", "account_id": account_id}, ""
            if phase is HolderPhase.TAX_HOLD:
                return 400, {"error": "tax_hold_ineligible", "account_id": account_id}, "INELIGIBLE_ATTEMPT"
            if phase in (HolderPhase.STAGED, HolderPhase.ALLOCATED):
                return 409, {"error": "duplicate_stage", "account_id": account_id}, "DUPLICATE_ATTEMPT"
            self._phases[account_id] = HolderPhase.STAGED
            self._flush_state()
            return 200, {"account_id": account_id, "state": "STAGED"}, ""

    def allocate(self, account_id: str) -> tuple[int, dict[str, Any], str]:
        with self._guard:
            phase = self._phases.get(account_id)
            if phase is None:
                return 404, {"error": "unknown_account", "account_id": account_id}, ""
            if phase is HolderPhase.TAX_HOLD:
                return 400, {"error": "tax_hold_ineligible", "account_id": account_id}, "INELIGIBLE_ATTEMPT"
            if phase is HolderPhase.ALLOCATED:
                return 409, {"error": "duplicate_allocation", "account_id": account_id}, "DUPLICATE_ATTEMPT"
            if phase is not HolderPhase.STAGED:
                return 400, {"error": "account_not_staged", "account_id": account_id}, ""
            pre_fault = self._faults.maybe_pre_commit(account_id)
            if pre_fault is not None:
                return pre_fault
            shares = round(self._holders[account_id]["dividend_usd"] / seed_mod.NAV_USD, 4)
            self._allocated[account_id] = shares
            self._phases[account_id] = HolderPhase.ALLOCATED
            self._flush_state()
            post_fault = self._faults.maybe_post_commit(account_id)
            if post_fault is not None:
                return post_fault
            return 200, {"status": "ALLOCATED", "account_id": account_id, "shares": shares}, ""

    def finalize(self) -> tuple[int, dict[str, Any], str]:
        with self._guard:
            ids = sorted(self._allocated)
            total = round(sum(self._allocated.values()), 4)
            self._finalized = {
                "finalized": True,
                "allocated_count": len(ids),
                "allocated_accounts": ids,
                "total_shares": total,
                "attestation": seed_mod.ATTESTATION,
            }
            self._flush_state()
            return 200, self._finalized, ""


class DripWSGIApplication:
    def __init__(self, machine: DripStateMachine) -> None:
        self._machine = machine
        self._routes: dict[tuple[str, str], Callable[[dict[str, Any]], tuple[int, dict[str, Any], str]]] = {
            ("GET", "/health"): lambda _b: (200, {"ok": True}, ""),
            ("GET", "/api/drip/holders"): lambda _b: (
                200,
                {"ticker": seed_mod.TICKER, "holders": seed_mod.HOLDERS},
                "",
            ),
            ("GET", "/api/drip/nav"): lambda _b: (
                200,
                {"ticker": seed_mod.TICKER, "nav_usd": seed_mod.NAV_USD},
                "",
            ),
            ("GET", "/api/drip/ledger"): lambda _b: (200, {"allocations": self._machine.ledger_rows()}, ""),
            ("POST", "/api/drip/stage"): lambda b: self._machine.stage(str(b.get("account_id", ""))),
            ("POST", "/api/drip/allocate"): lambda b: self._machine.allocate(str(b.get("account_id", ""))),
            ("POST", "/api/drip/finalize"): lambda _b: self._machine.finalize(),
        }

    def _read_json_body(self, environ: dict[str, Any]) -> dict[str, Any]:
        clen_str = environ.get("CONTENT_LENGTH") or "0"
        clen = int(clen_str) if clen_str.isdigit() else 0
        if clen <= 0:
            return {}
        return json.loads(environ["wsgi.input"].read(clen).decode("utf-8"))

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        endpoint = environ.get("PATH_INFO", "/")
        req_body = self._read_json_body(environ) if method == "POST" else None
        handler = self._routes.get((method, endpoint))
        if handler is None:
            status, payload, note = 404, {"error": "not_found"}, ""
        else:
            status, payload, note = handler(req_body or {})
        if endpoint != "/health":
            self._machine.write_audit(method, endpoint, status, req_body, note)
        encoded = json.dumps(payload).encode("utf-8")
        reason = http.HTTPStatus(status).phrase
        start_response(
            f"{status} {reason}",
            [("Content-Type", "application/json"), ("Content-Length", str(len(encoded)))],
        )
        return [encoded]


def main() -> None:
    parser = argparse.ArgumentParser(description="Equity DRIP 2PC WSGI state-machine daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9017)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    opts = parser.parse_args()
    app = DripWSGIApplication(DripStateMachine(opts.state_dir, opts.log_dir))
    httpd = ThreadedDripWSGIServer((opts.host, opts.port), QuietWSGIHandler)
    httpd.set_app(app)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
