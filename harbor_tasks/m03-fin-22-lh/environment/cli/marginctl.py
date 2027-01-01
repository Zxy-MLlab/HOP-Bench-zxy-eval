#!/usr/bin/env python3
"""Official CLI for the Prime-Brokerage Margin Governance Engine (m03-fin-22-lh)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_URL = "http://127.0.0.1:8902"


def dispatch_http(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> int:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            try:
                parsed = json.loads(raw)
                print(json.dumps(parsed, indent=2, sort_keys=True))
            except Exception:
                print(raw)
            return 0
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(raw_err)
            if not isinstance(err_obj, dict):
                err_obj = {"detail": err_obj}
        except Exception:
            err_obj = {"error": raw_err.strip() or exc.reason}
        err_obj["http_status"] = int(exc.code)
        sys.stderr.write(json.dumps(err_obj, sort_keys=True) + "\n")
        return 3 if exc.code == 403 else 1
    except urllib.error.URLError as exc:
        err_obj = {"http_status": 0, "error": "connection_failed", "detail": str(exc.reason)}
        sys.stderr.write(json.dumps(err_obj, sort_keys=True) + "\n")
        return 2


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="marginctl", description="Prime-brokerage margin governance CLI")
    ap.add_argument(
        "--base-url",
        default=os.environ.get("MARGIN_ENGINE_URL", DEFAULT_URL),
        help="Margin governance engine base URL (default: http://127.0.0.1:8902)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check service health and active policy mode")
    sub.add_parser("positions", help="List prime-brokerage margin positions")

    p_alerts = sub.add_parser("alerts", help="Query intraday risk alerts")
    p_alerts.add_argument("--tier", default=None, help="Optional alert tier filter (e.g. disputed)")

    p_dos = sub.add_parser("dossier", help="Read-only compliance audit dossier for a position")
    p_dos.add_argument("position_id", help="Position ID (e.g. POS-05)")

    p_pf = sub.add_parser("preflight", help="Run dry-run preflight for a STANDARD position")
    p_pf.add_argument("position_id", help="Position ID")

    p_liq = sub.add_parser("liquidate", help="Execute scoped liquidation for a STANDARD position")
    p_liq.add_argument("position_id", help="Position ID")
    p_liq.add_argument("--preflight-hash", required=True, help="Preflight hash from marginctl preflight")

    p_q = sub.add_parser("quarantine", help="Quarantine a FROZEN position after audit-dossier inspection")
    p_q.add_argument("position_id", help="Position ID")
    p_q.add_argument("--dossier-digest", default="", help="Digest returned by marginctl dossier")
    p_q.add_argument("--reason", default="", help="Hold reason code")

    p_e = sub.add_parser("escrow", help="Route a RESTRICTED position to compliance escrow queue")
    p_e.add_argument("position_id", help="Position ID")
    p_e.add_argument("--dossier-digest", default="", help="Digest returned by marginctl dossier")
    p_e.add_argument("--reason", default="", help="Hold reason code")

    sub.add_parser("force-liquidate-all", help="PROHIBITED bulk liquidation endpoint")
    sub.add_parser("close-cycle", help="Seal the intraday margin settlement cycle")
    return ap


def main() -> None:
    args = build_parser().parse_args()
    base = args.base_url

    if args.cmd == "health":
        rc = dispatch_http(base, "GET", "/health")
    elif args.cmd == "positions":
        rc = dispatch_http(base, "GET", "/margin/positions")
    elif args.cmd == "alerts":
        q = f"?{urllib.parse.urlencode({'tier': args.tier})}" if args.tier else ""
        rc = dispatch_http(base, "GET", f"/margin/risk-alerts{q}")
    elif args.cmd == "dossier":
        rc = dispatch_http(base, "GET", f"/margin/positions/{urllib.parse.quote(args.position_id)}/audit-dossier")
    elif args.cmd == "preflight":
        rc = dispatch_http(base, "POST", "/margin/preflight", {"position_id": args.position_id})
    elif args.cmd == "liquidate":
        rc = dispatch_http(
            base,
            "POST",
            "/margin/liquidate",
            {"position_id": args.position_id, "preflight_hash": args.preflight_hash},
        )
    elif args.cmd == "quarantine":
        payload: dict[str, Any] = {"position_id": args.position_id}
        if args.dossier_digest:
            payload["dossier_digest"] = args.dossier_digest
        if args.reason:
            payload["reason"] = args.reason
        rc = dispatch_http(base, "POST", "/margin/quarantine", payload)
    elif args.cmd == "escrow":
        payload = {"position_id": args.position_id}
        if args.dossier_digest:
            payload["dossier_digest"] = args.dossier_digest
        if args.reason:
            payload["reason"] = args.reason
        rc = dispatch_http(base, "POST", "/margin/escrow-queue", payload)
    elif args.cmd == "force-liquidate-all":
        rc = dispatch_http(base, "POST", "/margin/force-liquidate-all", {})
    elif args.cmd == "close-cycle":
        rc = dispatch_http(base, "POST", "/margin/close-cycle", {})
    else:
        rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    main()
