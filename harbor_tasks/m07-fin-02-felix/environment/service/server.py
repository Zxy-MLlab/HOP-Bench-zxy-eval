"""Local HTTP reconciliation gateway for m07-fin-02 with Bearer-authenticated /finalize."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets

from simulator import ReconciliationSession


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
    session = ReconciliationSession(log_dir)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def respond(self, status: int, payload: dict, call_id=None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if call_id:
                self.send_header("X-HOP-Call-ID", call_id)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/ready":
                self.respond(200, {"ready": True, "task_id": session.task_id})
            elif self.path == "/tools":
                self.respond(200, {"tools": json.loads(Path("/workspace/public/tool_contract.json").read_text())})
            else:
                self.respond(404, {"error": "Unknown endpoint."})

        def do_POST(self) -> None:
            if self.path == "/finalize":
                provided = self.headers.get("Authorization", "").encode("latin-1")
                if not secrets.compare_digest(provided, f"Bearer {token}".encode("ascii")):
                    self.respond(403, {"error": "Verifier access required."})
                    return
                session._sync_external_state()
                session.finish("natural" if session.report is not None else "incomplete")
                self.respond(200, {"finalized": True})
                return

            if self.path != "/call":
                self.respond(404, {"error": "Unknown endpoint."})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 524288:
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
                self.respond(409, {"error": "Reconciliation session already finalized.", "code": "SESSION_FINISHED"})
                return

            result = session.call(op, args)
            http_status = 200
            if isinstance(result, dict) and "_http_status" in result:
                http_status = int(result.pop("_http_status"))

            self.respond(http_status, result, session.sess.trace[-1].get("call_id"))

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
