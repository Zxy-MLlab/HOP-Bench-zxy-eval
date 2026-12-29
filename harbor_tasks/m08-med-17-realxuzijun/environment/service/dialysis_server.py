#!/usr/bin/env python3
"""WSGI + Functional Response Builder service for Dialysis Unit Roster (m08-med-17-realxuzijun)."""
from __future__ import annotations

import argparse
import json
import re
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Callable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from dialysis_chairs import GENESIS_DIGEST, OPENING_CHAIRS, SHIFT_ORDER, SHIFT_PRESCRIPTIONS
from dialysis_repo import DialysisLedgerRepo, LedgerReply


class ConcurrentWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class MutedWSGIHandler(WSGIRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return


# ---- Functional response builders ----

def json_ok(payload: dict, *, detail: dict | None = None, audit: bool = True) -> LedgerReply:
    return LedgerReply(200, payload, detail or {}, should_audit=audit)


def json_err(code: int, message: str, *, detail: dict | None = None, audit: bool = True) -> LedgerReply:
    return LedgerReply(code, {"error": message}, detail or {}, should_audit=audit)


def read_body_dict(environ: dict) -> dict | None:
    try:
        nbytes = int(environ.get("CONTENT_LENGTH") or "0")
    except ValueError:
        return None
    raw = environ["wsgi.input"].read(nbytes) if nbytes > 0 else b""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def serialize_wsgi(start_response, reply: LedgerReply) -> list[bytes]:
    encoded = json.dumps(reply.body, indent=2).encode("utf-8")
    status_line = f"{reply.code} {HTTPStatus(reply.code).phrase}"
    start_response(
        status_line,
        [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(encoded))),
        ],
    )
    return [encoded]


# ---- Endpoint functions ----

def handle_health(_repo: DialysisLedgerRepo, _match: re.Match, _body: dict | None) -> LedgerReply:
    return json_ok({"status": "ok", "service": "dialysis_ro"}, audit=False)


def handle_status(repo: DialysisLedgerRepo, _match: re.Match, _body: dict | None) -> LedgerReply:
    return json_ok(repo.read_status().to_payload())


def handle_opening(repo: DialysisLedgerRepo, _match: re.Match, _body: dict | None) -> LedgerReply:
    if repo.is_opening_locked():
        return json_err(410, "opening_locked_after_am_dialysis_handoff")
    return json_ok(
        {
            "genesis_digest": GENESIS_DIGEST,
            "shift_order": list(SHIFT_ORDER),
            "chairs": OPENING_CHAIRS,
        }
    )


def handle_shift_rx(_repo: DialysisLedgerRepo, match: re.Match, _body: dict | None) -> LedgerReply:
    shift = match.group("shift")
    if shift not in SHIFT_PRESCRIPTIONS:
        return json_err(404, f"unknown_shift:{shift}")
    return json_ok(
        {"shift": shift, "prescriptions": SHIFT_PRESCRIPTIONS[shift]},
        detail={"shift": shift},
    )


def handle_checkpoint(repo: DialysisLedgerRepo, match: re.Match, _body: dict | None) -> LedgerReply:
    shift = match.group("shift")
    record = repo.find_checkpoint(shift)
    if record is None:
        return json_err(404, f"checkpoint_not_found:{shift}")
    return json_ok(record.to_payload(), detail={"shift": shift})


def handle_handoff(repo: DialysisLedgerRepo, _match: re.Match, body: dict | None) -> LedgerReply:
    if body is None:
        return json_err(400, "invalid_json")
    return repo.commit_handoff(
        shift=body.get("shift"),
        parent_digest=body.get("parent_digest"),
        chairs_raw=body.get("chairs"),
    )


def handle_archive(repo: DialysisLedgerRepo, _match: re.Match, body: dict | None) -> LedgerReply:
    if body is None:
        return json_err(400, "invalid_json")
    return repo.archive_day(body.get("final_handoff_digest"))


RouteFn = Callable[[DialysisLedgerRepo, re.Match, dict | None], LedgerReply]

ROUTES: tuple[tuple[str, re.Pattern[str], RouteFn], ...] = (
    ("GET", re.compile(r"^/health$"), handle_health),
    ("GET", re.compile(r"^/api/dialysis/status$"), handle_status),
    ("GET", re.compile(r"^/api/dialysis/opening$"), handle_opening),
    ("GET", re.compile(r"^/api/dialysis/shifts/(?P<shift>[^/]*)$"), handle_shift_rx),
    ("GET", re.compile(r"^/api/dialysis/checkpoint/(?P<shift>[^/]*)$"), handle_checkpoint),
    ("POST", re.compile(r"^/api/dialysis/handoff$"), handle_handoff),
    ("POST", re.compile(r"^/api/dialysis/archive$"), handle_archive),
)


def build_wsgi_app(repo: DialysisLedgerRepo):
    def application(environ: dict, start_response) -> list[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        body = read_body_dict(environ) if method == "POST" else None

        reply: LedgerReply | None = None
        if method == "POST" and body is None:
            reply = json_err(400, "invalid_json")
        else:
            for route_method, pattern, handler in ROUTES:
                if route_method != method:
                    continue
                matched = pattern.match(path)
                if matched is not None:
                    reply = handler(repo, matched, body)
                    break

        if reply is None:
            reply = json_err(404, "not_found")

        response_chunks = serialize_wsgi(start_response, reply)
        if reply.should_audit:
            repo.record_audit(method, path, reply.code, reply.audit_detail)
        return response_chunks

    return application


def main() -> None:
    parser = argparse.ArgumentParser(description="Dialysis Roster WSGI Service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8982)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/dialysis_ro/dialysis.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    cfg = parser.parse_args()

    repo = DialysisLedgerRepo(cfg.db, cfg.log_dir, cfg.workspace)
    wsgi_app = build_wsgi_app(repo)
    httpd = make_server(
        cfg.host,
        cfg.port,
        wsgi_app,
        server_class=ConcurrentWSGIServer,
        handler_class=MutedWSGIHandler,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
