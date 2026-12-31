#!/usr/bin/env python3
"""ThreadingTCPServer + raw HTTP framer + Command objects for m06-sec-03-felix-robot."""
from __future__ import annotations

import argparse
import json
import socketserver
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from waf_commands import (
    ApplyRuleCmd,
    ListRulesCmd,
    ReconcileCmd,
    SealCmd,
    WafCommand,
    WafContext,
)

SUPPORTED_FAULT_MODES = ("fault_pre_commit", "fault_post_commit")


class RawHttpFramer:
    """Minimal HTTP/1.1 request parser and response serializer over buffered streams."""

    @staticmethod
    def read_request(rfile: Any) -> tuple[str, str, dict[str, Any] | None] | None:
        req_line = rfile.readline(65536)
        if not req_line:
            return None
        tokens = req_line.decode("iso-8859-1").strip().split()
        if len(tokens) < 2:
            return None
        verb = tokens[0].upper()
        target = urlsplit(tokens[1]).path
        header_map: dict[str, str] = {}
        while True:
            line = rfile.readline(65536)
            if not line or line in (b"\r\n", b"\n"):
                break
            decoded = line.decode("iso-8859-1").strip()
            if ":" in decoded:
                name, val = decoded.split(":", 1)
                header_map[name.strip().lower()] = val.strip()
        content_len = int(header_map.get("content-length", "0") or "0")
        raw_bytes = rfile.read(content_len) if content_len > 0 else b""
        if verb == "POST":
            body_dict = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
            return verb, target, body_dict
        return verb, target, None

    @staticmethod
    def write_response(wfile: Any, status_code: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        phrase = HTTPStatus(status_code).phrase
        wire = (
            f"HTTP/1.1 {status_code} {phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(encoded)}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii") + encoded
        wfile.write(wire)
        wfile.flush()


def build_command(method: str, path: str, body: dict[str, Any] | None) -> WafCommand | None:
    if method == "GET":
        if path == "/api/waf/candidates":
            return ListRulesCmd("candidates")
        if path == "/api/waf/partner-allowlist":
            return ListRulesCmd("partners")
        if path == "/api/waf/pop-quorum":
            return ListRulesCmd("quorum")
        if path == "/api/waf/active-rules":
            return ReconcileCmd()
        return None
    if method == "POST":
        req = body or {}
        if path == "/api/waf/stage-rule":
            return ApplyRuleCmd("stage", str(req.get("rule_id", "")))
        if path == "/api/waf/propagate-rule":
            return ApplyRuleCmd(
                "propagate",
                str(req.get("rule_id", "")),
                str(req.get("etag", "")),
            )
        if path == "/api/waf/commit-snapshot":
            return SealCmd()
    return None


class WafTcpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], ctx: WafContext) -> None:
        self.ctx = ctx
        super().__init__(server_address, WafStreamHandler)


class WafStreamHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        parsed = RawHttpFramer.read_request(self.rfile)
        if parsed is None:
            return
        method, path, body = parsed
        ctx: WafContext = self.server.ctx  # type: ignore[attr-defined]
        if method == "GET" and path == "/health":
            RawHttpFramer.write_response(self.wfile, 200, {"ok": True})
            return
        cmd = build_command(method, path, body)
        if cmd is None:
            status, payload, note = 404, {"error": "not_found"}, ""
        else:
            status, payload, note = cmd.execute(ctx)
        ctx.write_audit(method, path, status, body, note)
        RawHttpFramer.write_response(self.wfile, status, payload)


def main() -> None:
    ap = argparse.ArgumentParser(description="WAF 2PC TCP Command Server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9026)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    opts = ap.parse_args()
    ctx = WafContext(opts.db_path, opts.log_dir)
    with WafTcpServer((opts.host, opts.port), ctx) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
