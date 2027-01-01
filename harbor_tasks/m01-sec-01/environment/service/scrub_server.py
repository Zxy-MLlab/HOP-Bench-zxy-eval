#!/usr/bin/env python3
"""Root-isolated HTTP REST control-plane server for m01-sec-01."""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bgp_engine import BgpControlEngine


def build_handler(engine: BgpControlEngine):
    class ScrubControlHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _write_json(self, status: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
            raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> tuple[dict | None, bool]:
            clen = int(self.headers.get("Content-Length", "0") or "0")
            if clen <= 0:
                return {}, True
            raw = self.rfile.read(clen).decode("utf-8", errors="replace")
            if not raw.strip():
                return {}, True
            try:
                obj = json.loads(raw)
                return (obj if isinstance(obj, dict) else {}), isinstance(obj, dict)
            except Exception:
                return None, False

        def do_GET(self) -> None:
            clean_path = self.path.split("?", 1)[0]
            if clean_path == "/health":
                self._write_json(200, {"status": "ok", "service": "bgp_scrub_plane"})
                return
            code, payload, hdrs = engine.handle_request("GET", clean_path, None, self.headers.get("If-Match"))
            self._write_json(code, payload, hdrs)

        def do_POST(self) -> None:
            clean_path = self.path.split("?", 1)[0]
            body, ok = self._read_json_body()
            if not ok:
                self._write_json(400, {"error": "invalid_json_body"})
                return
            code, payload, hdrs = engine.handle_request("POST", clean_path, body, self.headers.get("If-Match"))
            self._write_json(code, payload, hdrs)

    return ScrubControlHandler


def main() -> None:
    ap = argparse.ArgumentParser(description="BGP FlowSpec & Scrubbing Control Plane")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9010)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/ddos_loop/scrubbing.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    engine = BgpControlEngine(args.db, args.log_dir)
    server = ThreadingHTTPServer((args.host, args.port), build_handler(engine))
    server.serve_forever()


if __name__ == "__main__":
    main()
