#!/usr/bin/env python3
"""WSGI 2PC service for m06-sec-17-fyzev (SIEM Threat-Intel IOC Feed Ingestion Recovery)."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import ioc_seed as seed
from ioc_engine import EngineResponse, FaultKind, IocIngestionEngine

FAULT_MODES = (FaultKind.PRE_COMMIT.value, FaultKind.POST_COMMIT.value, FaultKind.STALE_LOCK.value)
PRE_COMMIT_LABEL = "fault_pre_commit"
POST_COMMIT_LABEL = "fault_post_commit"


class ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class SilentWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


class IocWsgiApp:
    """WSGI callable mapping SIEM IOC endpoints onto IocIngestionEngine."""

    def __init__(self, engine: IocIngestionEngine) -> None:
        self._engine = engine
        self._static_get: dict[str, dict[str, Any]] = {
            "/health": {"ok": True},
            "/api/ioc/bundles": {
                "siem_cluster": seed.SIEM_CLUSTER,
                "feed_cycle": seed.FEED_CYCLE,
                "bundles": seed.BUNDLES,
            },
            "/api/ioc/confidence-policy": {
                "required_tier": "VERIFIED_HIGH",
                "min_confidence_score": 85,
            },
            "/api/ioc/siem-quota": {
                "max_active_indicators": 5000,
                "current_active": 1120,
                "headroom": 3880,
            },
            "/api/ioc/rule-syntax": {
                "yara_engine": "4.5.1",
                "sigma_compiler": "OK",
                "schema_valid": True,
            },
        }

    def _decode_json_body(self, environ: dict[str, Any]) -> dict[str, Any]:
        raw_len = environ.get("CONTENT_LENGTH") or "0"
        size = int(raw_len)
        if size <= 0:
            return {}
        stream = environ["wsgi.input"]
        return json.loads(stream.read(size).decode("utf-8"))

    def _route_get(self, path: str) -> EngineResponse:
        if path == "/api/ioc/bundles":
            return EngineResponse(
                200,
                {
                    "siem_cluster": seed.SIEM_CLUSTER,
                    "feed_cycle": seed.FEED_CYCLE,
                    "bundles": self._engine.list_bundles(),
                },
            )
        if path in self._static_get:
            return EngineResponse(200, dict(self._static_get[path]))
        if path == "/api/ioc/ingest-ledger":
            rows = [asdict(item) for item in self._engine.list_ingestions()]
            return EngineResponse(200, {"ingestions": rows})
        return EngineResponse(404, {"error": "not_found"})

    def _route_post(self, path: str, body: dict[str, Any]) -> EngineResponse:
        if path == "/api/ioc/stage":
            return self._engine.stage_bundle(str(body.get("bundle_id", "")))
        if path == "/api/ioc/commit":
            return self._engine.commit_bundle(
                str(body.get("bundle_id", "")),
                str(body.get("etag", "")),
            )
        if path == "/api/ioc/activate-ruleset":
            return self._engine.activate_ruleset()
        return EngineResponse(404, {"error": "not_found"})

    def __call__(
        self,
        environ: dict[str, Any],
        start_response: Callable[[str, list[tuple[str, str]]], Any],
    ) -> Iterable[bytes]:
        verb = environ.get("REQUEST_METHOD", "GET").upper()
        route = environ.get("PATH_INFO", "/")
        req_payload: dict[str, Any] | None = None

        if verb == "GET":
            outcome = self._route_get(route)
        elif verb == "POST":
            req_payload = self._decode_json_body(environ)
            outcome = self._route_post(route, req_payload)
        else:
            outcome = EngineResponse(404, {"error": "not_found"})

        if route != "/health":
            self._engine.record_audit(verb, route, outcome.status, req_payload, outcome.audit_note)

        encoded = json.dumps(outcome.body).encode("utf-8")
        phrase = HTTPStatus(outcome.status).phrase
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(encoded))),
        ]
        start_response(f"{outcome.status} {phrase}", headers)
        return [encoded]


def parse_cli() -> argparse.Namespace:
    cli = argparse.ArgumentParser(description="SIEM IOC 2PC WSGI service")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9030)
    cli.add_argument("--db-path", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    return cli.parse_args()


def main() -> None:
    opts = parse_cli()
    engine = IocIngestionEngine(opts.db_path, opts.log_dir)
    app = IocWsgiApp(engine)
    with make_server(
        opts.host,
        opts.port,
        app,
        server_class=ThreadedWSGIServer,
        handler_class=SilentWSGIHandler,
    ) as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
