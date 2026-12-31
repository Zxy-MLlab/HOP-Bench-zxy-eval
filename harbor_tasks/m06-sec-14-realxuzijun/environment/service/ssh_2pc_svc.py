#!/usr/bin/env python3
"""WSGI HTTP front-end for SSH Bastion Key-Revocation 2PC Sync (m06-sec-14-realxuzijun)."""
from __future__ import annotations

import argparse
from http import HTTPStatus
import json
from pathlib import Path
import socketserver
from typing import Any, Callable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from ssh_krl_engine import ActionOutcome, BastionKrlEngine, FaultInjectionMode


SUPPORTED_FAULT_MODES: tuple[str, str] = (
    FaultInjectionMode.PRE_COMMIT.value,
    FaultInjectionMode.POST_COMMIT.value,
)


def create_bastion_wsgi(engine: BastionKrlEngine) -> Callable[..., list[bytes]]:
    """Return a WSGI callable backed by BastionKrlEngine."""

    def decode_payload(env: dict[str, Any]) -> dict[str, Any]:
        length_hdr = env.get("CONTENT_LENGTH", "").strip()
        nbytes = int(length_hdr) if length_hdr.isdigit() else 0
        if nbytes <= 0:
            return {}
        data = env["wsgi.input"].read(nbytes)
        return json.loads(data.decode("utf-8")) if data else {}

    def dispatch(verb: str, path: str, body: dict[str, Any] | None) -> ActionOutcome:
        match (verb, path):
            case ("GET", "/health"):
                return ActionOutcome(200, {"ok": True})
            case ("GET", "/api/ssh/keys"):
                return engine.fetch_keys()
            case ("GET", "/api/ssh/breakglass"):
                return engine.fetch_breakglass()
            case ("GET", "/api/ssh/bastions"):
                return engine.fetch_bastions()
            case ("GET", "/api/ssh/krl"):
                return engine.fetch_krl()
            case ("POST", "/api/ssh/quarantine"):
                return engine.phase_one_quarantine(str((body or {}).get("key_id", "")))
            case ("POST", "/api/ssh/revoke"):
                return engine.phase_two_revoke(
                    str((body or {}).get("key_id", "")),
                    str((body or {}).get("etag", "")),
                    str((body or {}).get("recovery_proof", "")),
                )
            case ("POST", "/api/ssh/publish-krl"):
                return engine.publish_krl_bundle()
            case _:
                return ActionOutcome(404, {"error": "not_found"})

    def wsgi_entry(env: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        verb = env.get("REQUEST_METHOD", "GET").upper()
        path = env.get("PATH_INFO", "/")
        req_doc = decode_payload(env) if verb == "POST" else None
        result = dispatch(verb, path, req_doc)

        if path != "/health":
            engine.journal.emit(verb, path, result.http_status, req_doc, result.audit_flag)

        raw = json.dumps(result.body).encode("utf-8")
        status_obj = HTTPStatus(result.http_status)
        start_response(
            f"{status_obj.value} {status_obj.phrase}",
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(raw))),
            ],
        )
        return [raw]

    return wsgi_entry


def launch_wsgi_daemon(host: str, port: int, db_path: Path, log_dir: Path) -> None:
    server_cls = type(
        "BastionThreadedWsgi",
        (socketserver.ThreadingMixIn, WSGIServer),
        {"daemon_threads": True, "allow_reuse_address": True},
    )
    handler_cls = type(
        "SilentBastionHandler",
        (WSGIRequestHandler,),
        {"log_message": lambda self, *args: None},
    )
    engine = BastionKrlEngine(db_path, log_dir)
    app = create_bastion_wsgi(engine)
    httpd = make_server(host, port, app, server_class=server_cls, handler_class=handler_cls)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


def main() -> None:
    ap = argparse.ArgumentParser(prog="ssh_2pc_svc")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9027)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ns = ap.parse_args()
    launch_wsgi_daemon(ns.host, ns.port, ns.db_path, ns.log_dir)


if __name__ == "__main__":
    main()
