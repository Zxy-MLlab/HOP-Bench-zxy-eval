#!/usr/bin/env python3
"""Table-driven HTTP adapter for m01-sec-02-fyzev SOC containment service."""
from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from containment_engine import ContainmentLedger

RouteAction = Callable[[ContainmentLedger, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]]


def _route_table() -> list[tuple[str, re.Pattern[str], RouteAction]]:
    return [
        ("GET", re.compile(r"^/api/v2/status$"), lambda eng, _m, _b: eng.get_status()),
        ("GET", re.compile(r"^/api/v2/rules$"), lambda eng, _m, _b: eng.get_rules()),
        ("GET", re.compile(r"^/api/v2/archive/replay$"), lambda eng, _m, _b: eng.get_archive_replay()),
        ("GET", re.compile(r"^/api/v2/git/tags$"), lambda eng, _m, _b: eng.get_git_tags()),
        (
            "GET",
            re.compile(r"^/api/v2/alerts/(?P<alert_id>[A-Za-z0-9_-]+)/attest$"),
            lambda eng, m, _b: eng.attest_alert(m["alert_id"]),
        ),
        (
            "POST",
            re.compile(r"^/api/v2/alerts/(?P<alert_id>[A-Za-z0-9_-]+)/reroute$"),
            lambda eng, m, b: eng.reroute_alert(m["alert_id"], str(b.get("channel", ""))),
        ),
        (
            "POST",
            re.compile(r"^/api/v2/alerts/(?P<alert_id>[A-Za-z0-9_-]+)/defer$"),
            lambda eng, m, _b: eng.defer_alert(m["alert_id"]),
        ),
        (
            "POST",
            re.compile(r"^/api/v2/alerts/(?P<alert_id>[A-Za-z0-9_-]+)/revoke$"),
            lambda eng, m, b: eng.revoke_alert(
                m["alert_id"],
                str(b.get("receipt_id", "")),
                int(b.get("units", 0)),
            ),
        ),
        (
            "POST",
            re.compile(r"^/api/v2/alerts/(?P<alert_id>[A-Za-z0-9_-]+)/allocate$"),
            lambda eng, m, b: eng.allocate_alert(m["alert_id"], int(b.get("units", 0))),
        ),
        ("POST", re.compile(r"^/api/v2/wave/advance$"), lambda eng, _m, _b: eng.advance_wave()),
        ("POST", re.compile(r"^/api/v2/seal$"), lambda eng, _m, _b: eng.seal_containment()),
    ]


class ContainmentServer(ThreadingHTTPServer):
    def __init__(self, addr: tuple[str, int], engine: ContainmentLedger) -> None:
        self.engine = engine
        self.routes = _route_table()
        super().__init__(addr, ContainmentHandler)


class ContainmentHandler(BaseHTTPRequestHandler):
    server: ContainmentServer

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _reply(self, status: int, payload: dict[str, Any], remaining: int) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(remaining))
        self.end_headers()
        self.wfile.write(raw)

    def _parse_json_body(self) -> tuple[bool, dict[str, Any]]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return True, {}
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return False, {}
        if not isinstance(obj, dict):
            return False, {}
        return True, obj

    def _dispatch(self, method: str) -> None:
        path = urlparse(self.path).path
        if method == "GET" and path == "/health":
            self._reply(200, {"status": "ok", "service": "m01-sec-02-fyzev"}, self.server.engine.calls_remaining())
            return

        req_body: dict[str, Any] = {}
        if method == "POST":
            ok, req_body = self._parse_json_body()
            if not ok:
                self._reply(400, {"error_code": "INVALID_JSON"}, self.server.engine.calls_remaining())
                return

        eng = self.server.engine
        with eng.lock:
            allowed, rem = eng.consume_call()
            if not allowed:
                payload = {"error_code": "SHIFT_BUDGET_EXHAUSTED"}
                eng.record_http(method, path, 429, req_body, payload)
                self._reply(429, payload, 0)
                return

            for r_method, pattern, action in self.server.routes:
                if r_method != method:
                    continue
                match = pattern.match(path)
                if not match:
                    continue
                try:
                    status, payload = action(eng, match.groupdict(), req_body)
                except (TypeError, ValueError) as exc:
                    status, payload = 400, {"error_code": "BAD_PARAMETERS", "detail": str(exc)}
                eng.record_http(method, path, status, req_body, payload)
                self._reply(status, payload, rem)
                return

            payload = {"error_code": "ROUTE_NOT_FOUND", "path": path}
            eng.record_http(method, path, 404, req_body, payload)
            self._reply(404, payload, rem)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")


def main() -> None:
    parser = argparse.ArgumentParser(description="SOC Identity Containment HTTP+Git Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8821)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    engine = ContainmentLedger(args.state_dir, args.log_dir)
    srv = ContainmentServer((args.host, args.port), engine)
    srv.serve_forever()


if __name__ == "__main__":
    main()
