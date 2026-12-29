#!/usr/bin/env python3
"""Asyncio raw HTTP/1.1 stream server with match/case router for m01-med-09-realxuzijun."""
from __future__ import annotations

import argparse
import asyncio
import http
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from trial_slot_repo import CALL_BUDGET, PROTOCOL_ID, TrialSlotRepo


def _reason_phrase(status: int) -> str:
    try:
        return http.HTTPStatus(status).phrase
    except ValueError:
        return "OK"


def _encode_http_response(status: int, payload: dict[str, Any]) -> bytes:
    body = (json.dumps(payload) + "\n").encode("utf-8")
    head = (
        f"HTTP/1.1 {status} {_reason_phrase(status)}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    return head + body


class AsyncTrialServer:
    def __init__(self, repo: TrialSlotRepo) -> None:
        self._repo = repo
        self._gate = asyncio.Lock()

    async def route_api(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        async with self._gate:
            with self._repo.connect() as conn:
                meta = self._repo.read_meta(conn)
                seq = int(meta["seq"]) + 1
                calls = int(meta["calls_used"]) + 1
                rnd_before = int(meta["current_round"])
                self._repo.write_meta(conn, "seq", str(seq))
                self._repo.write_meta(conn, "calls_used", str(calls))

                if calls > CALL_BUDGET:
                    self._repo.write_meta(conn, "budget_exceeded", "1")
                    over = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._repo.append_audit(seq, method, path, body, 429, rnd_before, calls, over)
                    return 429, over

                match (method, path):
                    case ("GET", "/api/trial/protocol"):
                        status, reply = 200, self._repo.protocol_overview(conn, meta, calls)
                    case ("GET", "/api/trial/cohorts"):
                        status, reply = 200, self._repo.list_cohorts(conn, rnd_before)
                    case ("GET", "/api/trial/screen-fails"):
                        status, reply = 200, self._repo.list_round_screen_fails(conn, rnd_before)
                    case ("POST", "/api/trial/record-screen-fail"):
                        status, reply = self._repo.record_screen_fail(conn, meta, str(body.get("fail_id", "")))
                    case ("POST", "/api/trial/cascade-slot"):
                        status, reply = self._repo.cascade_slot(
                            conn, meta, str(body.get("fail_id", "")), str(body.get("to_cohort", ""))
                        )
                    case ("POST", "/api/trial/advance-round"):
                        status, reply = self._repo.advance_round(conn, meta)
                    case ("GET", "/api/trial/convergence-check"):
                        status, reply = 200, self._repo.convergence_snapshot(conn, meta)
                    case ("POST", "/api/trial/lock-enrollment"):
                        status, reply = self._repo.lock_enrollment(conn, meta)
                    case _:
                        status, reply = 404, {"error": "unknown_endpoint", "method": method, "path": path}

                rnd_after = int(self._repo.read_meta(conn)["current_round"])
                self._repo.append_audit(seq, method, path, body, status, rnd_after, calls, reply)
                return status, reply

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
        except Exception:
            writer.close()
            await writer.wait_closed()
            return

        try:
            header_lines = raw_head.decode("iso-8859-1").split("\r\n")
            req_line = header_lines[0].split(" ")
            if len(req_line) < 2:
                writer.write(_encode_http_response(400, {"error": "malformed_request_line"}))
                await writer.drain()
                return

            method = req_line[0].upper()
            path = urlsplit(req_line[1]).path
            headers: dict[str, str] = {}
            for line in header_lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("expect", "").lower() == "100-continue":
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                await writer.drain()

            content_len = int(headers.get("content-length", "0") or "0")
            raw_body = await reader.readexactly(content_len) if content_len > 0 else b""

            if method == "GET" and path == "/health":
                status, reply = 200, {"status": "ok", "protocol_id": PROTOCOL_ID}
            elif method == "GET":
                status, reply = await self.route_api("GET", path, {})
            elif method == "POST":
                text = raw_body.decode("utf-8") if raw_body else "{}"
                try:
                    decoded = json.loads(text) if text.strip() else {}
                except Exception:
                    writer.write(_encode_http_response(400, {"error": "invalid_json"}))
                    await writer.drain()
                    return
                body_map = decoded if isinstance(decoded, dict) else {}
                status, reply = await self.route_api("POST", path, body_map)
            else:
                status, reply = 405, {"error": "method_not_allowed", "method": method}

            writer.write(_encode_http_response(status, reply))
            await writer.drain()
        except Exception:
            try:
                writer.write(_encode_http_response(500, {"error": "internal_server_error"}))
                await writer.drain()
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


async def serve(host: str, port: int, db_path: Path, log_dir: Path) -> None:
    repo = TrialSlotRepo(db_path, log_dir)
    app = AsyncTrialServer(repo)
    kwargs: dict[str, Any] = {}
    if os.name != "nt":
        kwargs["reuse_address"] = True
    server = await asyncio.start_server(app.handle_client, host, port, **kwargs)
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Asyncio oncology trial slot screening daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9009)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/trial_slot/trial_slots.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ns = parser.parse_args()
    try:
        asyncio.run(serve(ns.host, ns.port, ns.db, ns.log_dir))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
