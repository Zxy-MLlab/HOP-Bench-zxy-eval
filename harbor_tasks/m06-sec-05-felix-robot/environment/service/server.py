"""Local HTTP gateway serving m06-sec-05-felix-robot: Enterprise PKI HSM Signing & Certificate Transparency Gateway."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets

from simulator import PkiLifecycleSession

def serve(log_dir: Path, port: int, port_file: Path | None) -> None:
    os.umask(0o077)
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        log_dir.chmod(0o700)
    except OSError:
        pass

    if (log_dir / "normalized_trace.jsonl").exists():
        raise RuntimeError(f"Run logs already exist: {log_dir}")

    token = secrets.token_hex(32)
    (log_dir / "verifier.token").write_text(token, encoding="ascii")
    session = PkiLifecycleSession(log_dir)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def respond(self, status: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/ready":
                self.respond(200, {"ready": True, "task_id": session.task_id})
            elif self.path == "/tools":
                cpath = Path("/opt/hop/public/tool_contract.json")
                if not cpath.is_file():
                    cpath = Path(__file__).resolve().parents[1] / "public" / "tool_contract.json"
                self.respond(200, json.loads(cpath.read_text(encoding="utf-8")) if cpath.is_file() else {"tools": []})
            else:
                self.respond(404, {"error": "Unknown endpoint."})

        def do_POST(self) -> None:
            if self.path == "/finalize":
                provided = self.headers.get("Authorization", "").encode("latin-1")
                if not secrets.compare_digest(provided, f"Bearer {token}".encode("ascii")):
                    self.respond(403, {"error": "Verifier access required."})
                    return
                session.sync_external_state()
                session.finish("natural" if session.submitted_report is not None else "incomplete")
                self.respond(200, {"finalized": True})
                return

            if self.path != "/call":
                self.respond(404, {"error": "Unknown endpoint."})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 262144:
                    raise ValueError("Invalid request length.")
                payload = json.loads(self.rfile.read(length))
                op = payload["op"]
                args = payload.get("args", {})
                if not isinstance(op, str) or not isinstance(args, dict):
                    raise ValueError("Expected tool name string and arguments object.")
            except (ValueError, TypeError, KeyError, AttributeError) as err:
                self.respond(400, {"error": str(err), "code": "BAD_REQUEST"})
                return

            if session.finished:
                self.respond(409, {"error": "Session already finalized.", "code": "SESSION_FINISHED"})
                return

            result = session.call(op, args)

            if isinstance(result, dict) and result.pop("__drop_connection__", False):
                self.close_connection = True
                return

            http_status = 200
            extra_headers: dict[str, str] = {}
            if isinstance(result, dict) and "_http_status" in result:
                http_status = int(result.pop("_http_status"))
                if http_status == 429 and "retry_after_sec" in result:
                    extra_headers["Retry-After"] = str(result["retry_after_sec"])

            if session.submitted_report is not None and not session.finished:
                session.finish("natural")

            self.respond(http_status, result, extra_headers or None)

    try:
        with HTTPServer(("127.0.0.1", port), Handler) as server:
            if port_file is not None:
                port_file.write_text(str(server.server_port), encoding="ascii")
            server.serve_forever()
    finally:
        session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve",))
    parser.add_argument("--logs", type=Path, default=Path("/logs/hop"))
    parser.add_argument("--port", type=int, default=8087)
    parser.add_argument("--port-file", type=Path)
    args = parser.parse_args()
    serve(args.logs, args.port, args.port_file)

FAULT_MODES = {"pre_commit": "transient_unavailable", "post_commit": "Receipt unavailable"}
