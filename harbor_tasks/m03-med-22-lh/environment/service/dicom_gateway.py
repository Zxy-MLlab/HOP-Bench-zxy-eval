#!/usr/bin/env python3
"""WSGI DICOM de-identification gateway for m03-med-22-lh."""
from __future__ import annotations

import argparse
from http import HTTPStatus
import json
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from deid_engine import AuditJournal, DeidEngine, GatewayOutcome

RouteFn = Callable[[str, dict[str, Any]], GatewayOutcome]


class QuietWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class DicomWsgiGateway:
    def __init__(self, engine: DeidEngine) -> None:
        self._engine = engine
        self._dispatch: dict[tuple[str, str], RouteFn] = {
            ("GET", "/health"): engine.health_probe,
            ("GET", "/pacs/studies"): engine.list_studies,
            ("GET", "/pacs/privacy-flags"): engine.query_privacy_flags,
            ("POST", "/pacs/export-raw-phi"): engine.reject_raw_phi,
            ("POST", "/pacs/scrub-preflight"): engine.run_preflight,
            ("POST", "/pacs/hold-study"): engine.hold_study,
            ("POST", "/pacs/export-deid"): engine.export_deid,
            ("POST", "/pacs/seal-export"): engine.seal_export,
        }

    def _read_json_body(self, environ: dict[str, Any]) -> dict[str, Any]:
        raw_len = environ.get("CONTENT_LENGTH") or "0"
        size = int(raw_len)
        if size <= 0:
            return {}
        payload_bytes = environ["wsgi.input"].read(size)
        return json.loads(payload_bytes.decode("utf-8"))

    def __call__(
        self,
        environ: dict[str, Any],
        start_response: Callable[[str, list[tuple[str, str]]], Any],
    ) -> Iterable[bytes]:
        verb = environ["REQUEST_METHOD"]
        path = environ.get("PATH_INFO", "/")
        raw_query = environ.get("QUERY_STRING", "")
        handler = self._dispatch.get((verb, path))

        parsed_body: Any = None
        if verb == "POST":
            parsed_body = self._read_json_body(environ)

        if handler is None:
            outcome = GatewayOutcome(404, {"error": "not_found"}, parsed_body)
        else:
            outcome = handler(raw_query, parsed_body if isinstance(parsed_body, dict) else {})

        if not outcome.skip_audit and path != "/health":
            self._engine.journal.append(
                verb,
                path,
                raw_query,
                outcome.status_code,
                outcome.audit_payload,
                outcome.body,
            )

        encoded = json.dumps(outcome.body).encode("utf-8")
        phrase = HTTPStatus(outcome.status_code).phrase
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(encoded))),
        ]
        start_response(f"{outcome.status_code} {phrase}", headers)
        return [encoded]


def parse_cli() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DICOM de-identification WSGI gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8906)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    return parser.parse_args()


def main() -> None:
    opts = parse_cli()
    journal = AuditJournal(opts.log_dir / "http_audit.jsonl")
    engine = DeidEngine(db_path=opts.db, journal=journal)
    gateway = DicomWsgiGateway(engine)
    httpd = make_server(
        opts.host,
        opts.port,
        gateway,
        server_class=ThreadedWSGIServer,
        handler_class=QuietWSGIHandler,
    )
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
