#!/usr/bin/env python3
"""Regex route-table WSGI Telehealth RPM escalation daemon (m04-med-14-wrqgh)."""
from __future__ import annotations

import argparse
import http
import json
import re
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable, Match
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import rpm_seed
from rpm_machine import RpmCycleMachine

RouteHandler = Callable[[RpmCycleMachine, Match[str], dict[str, Any]], tuple[int, dict[str, Any]]]


def _on_health(_sm: RpmCycleMachine, _m: Match[str], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"ok": True}


def _on_cohorts(sm: RpmCycleMachine, _m: Match[str], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"cycles": list(rpm_seed.CYCLES), "cohorts": sm.fetch_cohorts()}


def _on_triage_rates(_sm: RpmCycleMachine, _m: Match[str], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"triage_rates_usd": dict(rpm_seed.TRIAGE_RATES_USD)}


def _on_sla_policy(_sm: RpmCycleMachine, _m: Match[str], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, dict(rpm_seed.SLA_POLICY)


def _on_cycle(sm: RpmCycleMachine, match: Match[str], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    cyc = match.group("cycle").upper()
    records = sm.emit_cycle_packets(cyc)
    if records is None:
        return 404, {"error": "unknown_cycle"}
    return 200, {"cycle": cyc, "records": records}


def _on_init_audit(sm: RpmCycleMachine, _m: Match[str], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    aid = sm.transition_open_audit()
    return 200, {"status": "INITIALIZED", "audit_id": aid}


def _on_stage(sm: RpmCycleMachine, _m: Match[str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    aid = str(body.get("audit_id", ""))
    active = list(body.get("active_cohorts") or [])
    pats = int(body.get("total_enrolled_patients", -1))
    ref = sm.transition_stage_escalations(aid, active, pats)
    if ref is None:
        return 400, {"error": "invalid_audit_id"}
    return 200, {"status": "STAGED", "stage_ref": ref}


def _on_finalize(sm: RpmCycleMachine, _m: Match[str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    ref = str(body.get("stage_ref", ""))
    net_usd = int(body.get("total_net_escalation_usd", -1))
    att = sm.transition_finalize_audit(ref, net_usd)
    if att is None:
        return 400, {"error": "invalid_stage_ref"}
    return 200, {"status": "FINALIZED", "attestation_code": att}


REGEX_ROUTE_TABLE: tuple[tuple[str, re.Pattern[str], RouteHandler], ...] = (
    ("GET", re.compile(r"^/health$"), _on_health),
    ("GET", re.compile(r"^/cli/cohorts$"), _on_cohorts),
    ("GET", re.compile(r"^/cli/triage-rates$"), _on_triage_rates),
    ("GET", re.compile(r"^/cli/sla-policy$"), _on_sla_policy),
    ("GET", re.compile(r"^/cli/cycle/(?P<cycle>[^/]+)$"), _on_cycle),
    ("POST", re.compile(r"^/cli/init-audit$"), _on_init_audit),
    ("POST", re.compile(r"^/cli/stage-escalations$"), _on_stage),
    ("POST", re.compile(r"^/cli/finalize-audit$"), _on_finalize),
)


class ThreadedRpmServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class MutedRpmHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def create_regex_wsgi_app(machine: RpmCycleMachine) -> Callable[[dict[str, Any], Callable[..., Any]], Iterable[bytes]]:
    def wsgi_entry(environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        verb = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        req_body: dict[str, Any] | None = None
        if verb == "POST":
            clen = environ.get("CONTENT_LENGTH") or "0"
            nbytes = int(clen) if clen.isdigit() else 0
            raw_in = environ["wsgi.input"].read(nbytes) if nbytes > 0 else b""
            req_body = json.loads(raw_in.decode("utf-8")) if raw_in else {}

        status, response_doc = 404, {"error": "not_found"}
        for route_verb, pattern, handler in REGEX_ROUTE_TABLE:
            if route_verb != verb:
                continue
            found = pattern.match(path)
            if found is not None:
                status, response_doc = handler(machine, found, req_body or {})
                break

        if path != "/health":
            machine.record_cli_event(verb, path, status, req_body)

        wire = json.dumps(response_doc).encode("utf-8")
        reason = http.HTTPStatus(status).phrase
        start_response(
            f"{status} {reason}",
            [("Content-Type", "application/json"), ("Content-Length", str(len(wire)))],
        )
        return [wire]

    return wsgi_entry


def main() -> None:
    cli = argparse.ArgumentParser(description="Telehealth RPM WSGI regex-router daemon")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9046)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    opts = cli.parse_args()
    machine = RpmCycleMachine(opts.state_dir, opts.log_dir)
    app = create_regex_wsgi_app(machine)
    httpd = make_server(
        opts.host,
        opts.port,
        app,
        server_class=ThreadedRpmServer,
        handler_class=MutedRpmHandler,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
