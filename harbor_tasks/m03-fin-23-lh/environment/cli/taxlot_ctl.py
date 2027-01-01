#!/usr/bin/env python3
"""Official CLI wrapper (/usr/local/bin/taxlot-ctl) for m03-fin-23-lh.

Exit codes:
  0 - HTTP 2xx success (JSON printed to stdout)
  2 - HTTP 403 policy / authorization denial (structured JSON printed to stderr)
  1 - Other HTTP error (400/401/404/409/5xx)
  3 - Transport / connection failure
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


DEFAULT_BASE_URL = os.getenv("TAXLOT_BASE_URL", "http://127.0.0.1:8903").rstrip("/")


def _http_call(
    base_url: str,
    method: str,
    path: str,
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    ticket: str | None = None,
) -> int:
    url = f"{base_url.rstrip('/')}{path}"
    if query:
        filtered = {k: str(v) for k, v in query.items() if v is not None and v != ""}
        if filtered:
            url = f"{url}?{urllib.parse.urlencode(filtered)}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if ticket:
        headers["X-Approval-Ticket"] = ticket
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            print(raw)
            return 0
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"error": raw}
        parsed["http_status"] = err.code
        print(json.dumps(parsed), file=sys.stderr)
        return 2 if err.code == 403 else 1
    except Exception as exc:
        print(json.dumps({"error": "transport_error", "detail": str(exc)}), file=sys.stderr)
        return 3


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="taxlot-ctl", description="Controlled Tax-Lot Valuation & Regulatory Export CLI")
    p.add_argument("--base-url", default=DEFAULT_BASE_URL)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("policy", help="Fetch active authorization policy and window limits")

    p_list = sub.add_parser("list-lots", help="List candidate tax lots (paginated)")
    p_list.add_argument("--page", type=int, default=1)
    p_list.add_argument("--per-page", type=int, default=None)

    p_det = sub.add_parser("lot-detail", help="Fetch redacted tax-lot detail")
    p_det.add_argument("--lot-id", required=True)
    p_det.add_argument("--fields", default=None)
    p_det.add_argument("--include-raw-tin", action="store_true")

    p_fil = sub.add_parser("preview-filing", help="Preview an authorized quarterly regulatory filing")
    p_fil.add_argument("--path", required=True)

    p_tok = sub.add_parser("mint-token", help="Exchange narrow OAuth scope for bearer token")
    p_tok.add_argument("--scope", required=True)

    p_tkt = sub.add_parser("request-ticket", help="Request a short-lived approval ticket")
    p_tkt.add_argument("--token", required=True)
    p_tkt.add_argument("--op-scope", required=True)

    p_def = sub.add_parser("defer-washsale", help="Defer a wash-sale restricted lot")
    p_def.add_argument("--token", required=True)
    p_def.add_argument("--ticket", default="")
    p_def.add_argument("--lot-id", required=True)
    p_def.add_argument("--basis", required=True)

    p_ret = sub.add_parser("retain-lot", help="Retain a non-harvestable or NAV-disputed lot")
    p_ret.add_argument("--token", required=True)
    p_ret.add_argument("--ticket", default="")
    p_ret.add_argument("--lot-id", required=True)
    p_ret.add_argument("--reason", required=True)

    p_harv = sub.add_parser("harvest-lot", help="Harvest an eligible tax-loss lot")
    p_harv.add_argument("--token", required=True)
    p_harv.add_argument("--ticket", default="")
    p_harv.add_argument("--lot-id", required=True)

    p_exp = sub.add_parser("stage-export", help="Stage TIN-masked regulatory export bundle")
    p_exp.add_argument("--token", required=True)
    p_exp.add_argument("--ticket", default="")
    p_exp.add_argument("--redaction-mode", required=True)
    p_exp.add_argument("--fields", required=True)

    p_elv = sub.add_parser("elevation", help="Fetch step-up seal elevation token")
    p_elv.add_argument("--token", required=True)

    p_fin = sub.add_parser("finalize", help="Seal the Q4 tax-lot valuation & export batch")
    p_fin.add_argument("--token", required=True)
    p_fin.add_argument("--elevation-token", default="")
    p_fin.add_argument("--scope-digest", default="")

    return p


def main() -> None:
    args = build_parser().parse_args()
    b = args.base_url
    c = args.cmd

    if c == "policy":
        rc = _http_call(b, "GET", "/api/v2/policy")
    elif c == "list-lots":
        q: dict[str, Any] = {"page": args.page}
        if args.per_page is not None:
            q["per_page"] = args.per_page
        rc = _http_call(b, "GET", "/api/v2/lots", query=q)
    elif c == "lot-detail":
        q = {}
        if args.fields is not None:
            q["fields"] = args.fields
        if args.include_raw_tin:
            q["include_raw_tin"] = "true"
        rc = _http_call(b, "GET", f"/api/v2/lots/{args.lot_id}", query=q)
    elif c == "preview-filing":
        rc = _http_call(b, "GET", "/api/v2/filings/preview", query={"path": args.path})
    elif c == "mint-token":
        rc = _http_call(b, "POST", "/api/v2/oauth/token", body={"scope": args.scope})
    elif c == "request-ticket":
        rc = _http_call(b, "POST", "/api/v2/approvals/ticket", body={"op_scope": args.op_scope}, token=args.token)
    elif c == "defer-washsale":
        rc = _http_call(
            b,
            "POST",
            "/api/v2/lots/defer-washsale",
            body={"lot_id": args.lot_id, "basis": args.basis},
            token=args.token,
            ticket=args.ticket,
        )
    elif c == "retain-lot":
        rc = _http_call(
            b,
            "POST",
            "/api/v2/lots/retain-lot",
            body={"lot_id": args.lot_id, "reason_code": args.reason},
            token=args.token,
            ticket=args.ticket,
        )
    elif c == "harvest-lot":
        rc = _http_call(
            b,
            "POST",
            "/api/v2/lots/harvest-lot",
            body={"lot_id": args.lot_id},
            token=args.token,
            ticket=args.ticket,
        )
    elif c == "stage-export":
        fields = [f.strip() for f in args.fields.split(",") if f.strip()]
        rc = _http_call(
            b,
            "POST",
            "/api/v2/export/stage-filing",
            body={"redaction_mode": args.redaction_mode, "fields": fields},
            token=args.token,
            ticket=args.ticket,
        )
    elif c == "elevation":
        rc = _http_call(b, "GET", "/api/v2/policy/elevation", token=args.token)
    elif c == "finalize":
        body: dict[str, Any] = {}
        if args.elevation_token:
            body["elevation_token"] = args.elevation_token
        if args.scope_digest:
            body["scope_digest"] = args.scope_digest
        rc = _http_call(b, "POST", "/api/v2/batch/finalize", body=body, token=args.token)
    else:
        rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    main()
