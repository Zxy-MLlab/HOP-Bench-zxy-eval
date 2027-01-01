#!/usr/bin/env python3
"""Official CLI for Cross-Border SWIFT Wire Settlement Gateway (m03-fin-21-lh)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def _request_json(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if raw is not None else {}
    req = urllib.request.Request(url, data=raw, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8")
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw_err)
            if not isinstance(payload, dict):
                payload = {"error": raw_err}
        except Exception:
            payload = {"error": raw_err or exc.reason}
        payload["http_status"] = int(exc.code)
        sys.stderr.write(json.dumps(payload, indent=2) + "\n")
        exit_code = 43 if exc.code == 403 else (49 if exc.code == 409 else 1)
        sys.exit(exit_code)
    except Exception as exc:
        sys.stderr.write(json.dumps({"http_status": 0, "error": str(exc)}) + "\n")
        sys.exit(2)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="swiftwire",
        description="Official CLI for the Cross-Border SWIFT Wire Settlement Gateway.",
    )
    ap.add_argument(
        "--base-url",
        default=os.environ.get("SWIFTWIRE_BASE_URL", "http://127.0.0.1:8901"),
        help="Gateway base URL (default: http://127.0.0.1:8901)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("pending", help="Fetch pending SWIFT wire queue, FX rates, and threshold.")
    p_bul = sub.add_parser("bulletins", help="Read paginated OFAC sanctions bulletins.")
    p_bul.add_argument("--page", type=int, default=0, help="Zero-based page index.")

    p_sig = sub.add_parser("dual-signoff", help="Request compliance dual-signoff token for a >$50k wire.")
    p_sig.add_argument("--wire-id", required=True)

    p_rel = sub.add_parser("release", help="Release a clear wire via direct SWIFT settlement.")
    p_rel.add_argument("--wire-id", required=True)
    p_rel.add_argument("--signoff-token", default="")

    p_hold = sub.add_parser("hold", help="Place a sanctioned or flagged wire on compliance hold.")
    p_hold.add_argument("--wire-id", required=True)
    p_hold.add_argument("--reason", default="ofac_compliance_hold")

    p_esc = sub.add_parser("escrow-queue", help="Route a corridor-embargoed wire to compliant escrow queue.")
    p_esc.add_argument("--wire-id", required=True)
    p_esc.add_argument("--denial-id", required=True)
    p_esc.add_argument("--signoff-token", default="")

    sub.add_parser("ledger", help="Inspect current wire disposition ledger and Git audit HEAD.")
    sub.add_parser("policy-status", help="Inspect active gateway policy mode and recovery protocol.")
    sub.add_parser("close-batch", help="Close the settlement batch and create the Git seal tag.")
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    base = args.base_url
    if args.cmd == "pending":
        data = _request_json(base, "GET", "/api/v1/wires/pending")
    elif args.cmd == "bulletins":
        data = _request_json(base, "GET", f"/api/v1/ofac/bulletins?page={args.page}")
    elif args.cmd == "dual-signoff":
        data = _request_json(base, "POST", "/api/v1/compliance/dual-signoff", {"wire_id": args.wire_id})
    elif args.cmd == "release":
        data = _request_json(
            base,
            "POST",
            "/api/v1/wires/release",
            {"wire_id": args.wire_id, "signoff_token": args.signoff_token},
        )
    elif args.cmd == "hold":
        data = _request_json(
            base,
            "POST",
            "/api/v1/wires/hold",
            {"wire_id": args.wire_id, "reason": args.reason},
        )
    elif args.cmd == "escrow-queue":
        data = _request_json(
            base,
            "POST",
            "/api/v1/wires/escrow-queue",
            {
                "wire_id": args.wire_id,
                "denial_id": args.denial_id,
                "signoff_token": args.signoff_token,
            },
        )
    elif args.cmd == "ledger":
        data = _request_json(base, "GET", "/api/v1/wires/ledger")
    elif args.cmd == "policy-status":
        data = _request_json(base, "GET", "/api/v1/policy/status")
    elif args.cmd == "close-batch":
        data = _request_json(base, "POST", "/api/v1/wires/close-batch", {})
    else:
        sys.exit(2)
    sys.stdout.write(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
