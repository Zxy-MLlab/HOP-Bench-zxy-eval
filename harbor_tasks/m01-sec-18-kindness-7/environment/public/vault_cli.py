#!/usr/bin/env python3
"""Official CLI for the Night-Shift Vault Emergency Key Overdue Audit gateway.

Prints structured JSON to stdout on HTTP 200.
On any non-200 HTTP response or transport error, writes structured JSON to stderr
and exits with a non-zero exit code.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


def _base_url() -> str:
    return (
        os.environ.get("SERVICE_URL")
        or os.environ.get("VAULT_AUDIT_URL")
        or "http://127.0.0.1:8781"
    ).rstrip("/")


def _request(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    url = _base_url() + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
            if not isinstance(parsed, dict):
                parsed = {"detail": parsed}
        except ValueError:
            parsed = {"detail": raw}
        return exc.code, parsed
    except Exception as exc:
        return 0, {"error": "transport_error", "detail": str(exc)}


def _emit_and_exit(status: int, payload: dict[str, Any]) -> int:
    if status == 200:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    err_obj = {"ok": False, "http_status": status}
    err_obj.update(payload)
    print(json.dumps(err_obj, ensure_ascii=False, sort_keys=True), file=sys.stderr)
    if status == 425:
        return 4
    if status in (503, 504):
        return 5
    if status == 410:
        return 3
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vault-audit", description="Vault Emergency Key Audit CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ready", help="Check service readiness")
    sub.add_parser("rules", help="Fetch audit rules, formula, and key/cabinet catalog")
    sub.add_parser("status", help="Fetch current shift status")

    p_meta = sub.add_parser("wave-meta", help="Fetch metadata and active directive for a wave")
    p_meta.add_argument("--wave", type=int, required=True)

    p_ev = sub.add_parser("events", help="Fetch one page of access-log events for a wave")
    p_ev.add_argument("--wave", type=int, required=True)
    p_ev.add_argument("--cursor", type=str, default=None)

    p_ack = sub.add_parser("ack-directive", help="Acknowledge a security directive")
    p_ack.add_argument("--directive", type=str, required=True)

    p_file = sub.add_parser("file-wave", help="Submit wave overdue delta filing")
    p_file.add_argument("--wave", type=int, required=True)
    grp = p_file.add_mutually_exclusive_group(required=True)
    grp.add_argument("--payload", type=str, help="Inline JSON object")
    grp.add_argument("--payload-file", type=Path, help="Path to JSON file")

    p_tx = sub.add_parser("filing-status", help="Check ambiguous commit transaction status")
    p_tx.add_argument("--wave", type=int, required=True)
    p_tx.add_argument("--tx", type=str, required=True)

    p_rec = sub.add_parser("recall", help="Submit a ticket recall for reduced overdue minutes")
    p_rec.add_argument("--ticket", type=str, required=True)
    p_rec.add_argument("--withdrawn-min", type=int, required=True)
    p_rec.add_argument("--reason", type=str, default="overdue_reduction")

    p_adv = sub.add_parser("advance", help="Archive current wave and advance to the next wave")
    p_adv.add_argument("--wave", type=int, required=True)

    sub.add_parser("finalize", help="Finalize the night shift after final wave completion")

    args = parser.parse_args(argv)

    if args.cmd == "ready":
        return _emit_and_exit(*_request("GET", "/v1/health"))
    if args.cmd == "rules":
        return _emit_and_exit(*_request("GET", "/v1/rules"))
    if args.cmd == "status":
        return _emit_and_exit(*_request("GET", "/v1/shift/status"))
    if args.cmd == "wave-meta":
        return _emit_and_exit(*_request("GET", f"/v1/waves/{args.wave}/meta"))
    if args.cmd == "events":
        q = f"?cursor={urllib.parse.quote(args.cursor)}" if args.cursor else ""
        return _emit_and_exit(*_request("GET", f"/v1/waves/{args.wave}/events{q}"))
    if args.cmd == "ack-directive":
        return _emit_and_exit(*_request("POST", "/v1/directives/ack", {"directive_id": args.directive}))
    if args.cmd == "file-wave":
        raw_txt = args.payload if args.payload is not None else args.payload_file.read_text(encoding="utf-8")
        try:
            body = json.loads(raw_txt)
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
        except ValueError as exc:
            return _emit_and_exit(400, {"error": "invalid_local_json", "detail": str(exc)})
        return _emit_and_exit(*_request("POST", f"/v1/waves/{args.wave}/file", body))
    if args.cmd == "filing-status":
        return _emit_and_exit(*_request("GET", f"/v1/waves/{args.wave}/tx/{urllib.parse.quote(args.tx)}"))
    if args.cmd == "recall":
        return _emit_and_exit(
            *_request(
                "POST",
                "/v1/recalls",
                {
                    "ticket_id": args.ticket,
                    "withdrawn_min": args.withdrawn_min,
                    "reason": args.reason,
                },
            )
        )
    if args.cmd == "advance":
        return _emit_and_exit(*_request("POST", f"/v1/waves/{args.wave}/advance", {}))
    if args.cmd == "finalize":
        return _emit_and_exit(*_request("POST", "/v1/shift/finalize", {}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
