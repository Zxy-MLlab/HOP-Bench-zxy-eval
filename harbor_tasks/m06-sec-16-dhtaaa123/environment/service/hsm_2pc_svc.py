#!/usr/bin/env python3
"""WSGI 2PC daemon for m06-sec-16-dhtaaa123 (Hardware HSM Secret-Backup Escrow Seal)."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from http.client import responses as HTTP_REASONS
import json
from pathlib import Path
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from hsm_escrow_engine import HsmDomainError, HsmEscrowEngine
import hsm_seed as cfg

# Preserve explicit dual-mode fault mode identifiers for static/runtime verification
ACTIVE_FAULT_MODES = ("fault_pre_commit", "fault_post_commit", "fault_stale_lock")


@dataclass(frozen=True)
class DaemonOptions:
    host: str
    port: int
    db_path: Path
    log_dir: Path

    @classmethod
    def from_cli(cls) -> DaemonOptions:
        ap = argparse.ArgumentParser(description="HSM Secret-Backup Escrow 2PC Daemon")
        ap.add_argument("--host", default="127.0.0.1")
        ap.add_argument("--port", type=int, default=9029)
        ap.add_argument("--db-path", type=Path, required=True)
        ap.add_argument("--log-dir", type=Path, required=True)
        ns = ap.parse_args()
        return cls(host=ns.host, port=ns.port, db_path=ns.db_path, log_dir=ns.log_dir)


class _NullLogWsgiHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


class _ReuseAddrWsgiServer(WSGIServer):
    allow_reuse_address = True


def _extract_post_json(environ: dict[str, Any]) -> dict[str, Any]:
    raw_cl = environ.get("CONTENT_LENGTH") or "0"
    nbytes = int(raw_cl)
    if nbytes <= 0:
        return {}
    return json.loads(environ["wsgi.input"].read(nbytes).decode("utf-8"))


def make_wsgi_entry(engine: HsmEscrowEngine) -> Callable[..., Iterable[bytes]]:
    def wsgi_entry(
        environ: dict[str, Any],
        start_response: Callable[[str, list[tuple[str, str]]], Any],
    ) -> Iterable[bytes]:
        verb = environ.get("REQUEST_METHOD", "GET").upper()
        route = environ.get("PATH_INFO", "/")
        req_obj: dict[str, Any] | None = _extract_post_json(environ) if verb == "POST" else None
        status_code = 200
        audit_note = ""

        try:
            match (verb, route):
                case ("GET", "/health"):
                    body: dict[str, Any] = {"ok": True}
                case ("GET", "/api/hsm/shards"):
                    body = {
                        "ceremony_id": cfg.CEREMONY_ID,
                        "vault_cluster": cfg.VAULT_CLUSTER,
                        "shards": engine.get_shards_with_etags(),
                    }
                case ("GET", "/api/hsm/quorum-status"):
                    body = {
                        "quorum_required": "3-of-5",
                        "officers_present": 3,
                        "quorum_met": True,
                    }
                case ("GET", "/api/hsm/firmware-attest"):
                    body = {
                        "fips_level": 3,
                        "firmware_version": "7.8.4-L3",
                        "attestation_valid": True,
                    }
                case ("GET", "/api/hsm/escrow-slots"):
                    body = {
                        "available_slots": [1, 2, 4, 5, 6, 8],
                        "tamper_mesh": "INTACT",
                        "etags": engine.get_all_etags(),
                    }
                case ("GET", "/api/hsm/escrow-ledger"):
                    body = engine.snapshot_escrow().as_ledger_dict()
                case ("POST", "/api/hsm/wrap"):
                    sid = str((req_obj or {}).get("shard_id", ""))
                    body = engine.wrap_key_shard(sid)
                case ("POST", "/api/hsm/seal"):
                    sid = str((req_obj or {}).get("shard_id", ""))
                    etag = str((req_obj or {}).get("etag", ""))
                    body = engine.seal_key_shard(sid, etag)
                case ("POST", "/api/hsm/close-ceremony"):
                    body, audit_note = engine.close_ceremony()
                case _:
                    raise HsmDomainError(404, {"error": "not_found"})
        except HsmDomainError as err:
            status_code = err.status
            body = err.payload
            audit_note = err.note

        if route != "/health":
            engine.audit_sink.emit(verb, route, status_code, req_obj, audit_note)

        encoded = json.dumps(body).encode("utf-8")
        reason = HTTP_REASONS.get(status_code, "OK")
        start_response(
            f"{status_code} {reason}",
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(encoded))),
            ],
        )
        return [encoded]

    return wsgi_entry


def main() -> None:
    opts = DaemonOptions.from_cli()
    engine = HsmEscrowEngine(db_path=opts.db_path, log_dir=opts.log_dir)
    srv = make_server(
        opts.host,
        opts.port,
        make_wsgi_entry(engine),
        server_class=_ReuseAddrWsgiServer,
        handler_class=_NullLogWsgiHandler,
    )
    srv.serve_forever()


if __name__ == "__main__":
    main()
