#!/usr/bin/env python3
"""Threaded TCP HTTP/1.1 coordinator for ONC-304-RND Git-backed 2PC shipment service."""
from __future__ import annotations

import argparse
import json
import re
import socketserver
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import clinical_catalog as cat
from git_audit_ledger import GitAuditLedger

INCIDENT_RE = re.compile(r"^/api/rand/incident/([A-Za-z0-9_-]+)$")
ROLLBACK_RE = re.compile(r"^/api/rand/drafts/([A-Za-z0-9_-]+)/rollback$")
RECOVER_RE = re.compile(r"^/api/rand/nodes/([A-Za-z0-9_-]+)/recover$")
UNLOCK_RE = re.compile(r"^/api/rand/locks/([A-Za-z0-9_-]+)/unlock$")


class CoordinatorRouter:
    """Routes clinical-trial 2PC HTTP operations to the GitAuditLedger."""

    def __init__(self, ledger: GitAuditLedger) -> None:
        self.ledger = ledger

    def route(
        self,
        method: str,
        raw_path: str,
        payload: dict[str, Any] | None,
    ) -> tuple[int, dict[str, Any], str]:
        path = urlsplit(raw_path).path

        if method == "GET":
            if path == "/health":
                return 200, {"ok": True, "protocol_id": cat.PROTOCOL_ID}, ""
            if path == "/api/rand/sites":
                return (
                    200,
                    {
                        "protocol_id": cat.PROTOCOL_ID,
                        "wave_id": cat.WAVE_ID,
                        "sites": self.ledger.list_sites(),
                    },
                    "",
                )
            if path == "/api/rand/depot-stock":
                return 200, self.ledger.depot_stock_view(), ""
            if path == "/api/rand/cold-chain-policy":
                return (
                    200,
                    {
                        "protocol_id": cat.PROTOCOL_ID,
                        "temp_band_c": [2.0, 8.0],
                        "logger_required": True,
                        "max_excursion_min": 30,
                        "silent_commit_audit_mode": True,
                    },
                    "",
                )
            if path == "/api/rand/nodes":
                return 200, {"nodes": self.ledger.list_nodes()}, ""
            if path == "/api/rand/drafts":
                return 200, {"drafts": self.ledger.list_drafts()}, ""
            if path == "/api/rand/locks":
                return 200, {"locks": self.ledger.list_locks()}, ""
            if path == "/api/rand/shipment-ledger":
                return 200, {"shipments": self.ledger.fetch_shipments()}, ""
            m_inc = INCIDENT_RE.match(path)
            if m_inc:
                inc = self.ledger.get_incident(m_inc.group(1))
                if inc is None:
                    return 404, {"error": "unknown_incident", "incident_id": m_inc.group(1)}, ""
                return 200, inc, ""
            return 404, {"error": "not_found", "path": path}, ""

        if method == "POST":
            body = payload or {}
            if path == "/api/rand/reserve":
                return self.ledger.reserve_site(str(body.get("site_id", "")))
            if path == "/api/rand/ship":
                return self.ledger.ship_site(str(body.get("site_id", "")), str(body.get("etag", "")))
            if path == "/api/rand/finalize-wave":
                return self.ledger.finalize_wave()
            m_rb = ROLLBACK_RE.match(path)
            if m_rb:
                return self.ledger.rollback_draft(m_rb.group(1))
            m_rec = RECOVER_RE.match(path)
            if m_rec:
                return self.ledger.recover_node(m_rec.group(1))
            m_ul = UNLOCK_RE.match(path)
            if m_ul:
                return self.ledger.unlock_lease(m_ul.group(1))
            return 404, {"error": "not_found", "path": path}, ""

        return 405, {"error": "method_not_allowed", "method": method}, ""


class RandTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], router: CoordinatorRouter) -> None:
        self.router = router
        super().__init__(addr, RandConnectionHandler)


class RandConnectionHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        req_line = self.rfile.readline(65536)
        if not req_line:
            return
        parts = req_line.decode("iso-8859-1", errors="replace").strip().split(" ")
        if len(parts) < 2:
            return
        method, raw_path = parts[0].upper(), parts[1]
        headers: dict[str, str] = {}
        while True:
            hline = self.rfile.readline(65536)
            if not hline or hline in (b"\r\n", b"\n"):
                break
            decoded = hline.decode("iso-8859-1", errors="replace")
            if ":" in decoded:
                k, v = decoded.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        clen = int(headers.get("content-length", "0") or "0")
        body_obj: dict[str, Any] | None = None
        if clen > 0:
            raw_body = self.rfile.read(clen)
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
                body_obj = parsed if isinstance(parsed, dict) else {}
            except Exception:
                self._send_json(400, {"error": "invalid_json_body"})
                return

        srv: RandTCPServer = self.server  # type: ignore[assignment]
        status, resp_payload, note = srv.router.route(method, raw_path, body_obj)
        clean_path = urlsplit(raw_path).path
        if clean_path != "/health":
            srv.router.ledger.append_audit(method, clean_path, status, body_obj, note)
        self._send_json(status, resp_payload)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        phrase = HTTPStatus(status).phrase
        header = (
            f"HTTP/1.1 {status} {phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(encoded)}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii")
        self.wfile.write(header + encoded)
        self.wfile.flush()


def main() -> None:
    ap = argparse.ArgumentParser(description="ONC-304-RND 2PC Shipment Coordinator")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9024)
    ap.add_argument("--repo-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()

    ledger = GitAuditLedger(args.repo_dir, args.log_dir)
    router = CoordinatorRouter(ledger)
    with RandTCPServer((args.host, args.port), router) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
