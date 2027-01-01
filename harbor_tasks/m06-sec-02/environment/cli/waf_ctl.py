#!/usr/bin/env python3
"""Official CLI client for Edge WAF & Firewall Control Plane (m06-sec-02)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("WAF_CTL_URL", "http://127.0.0.1:8969").rstrip("/")


def _call(method: str, path: str, body: dict | None = None) -> tuple[int, dict, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            rem = resp.headers.get("X-Control-Calls-Remaining", "")
            return resp.status, json.loads(raw) if raw else {}, rem
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        rem = exc.headers.get("X-Control-Calls-Remaining", "") if exc.headers else ""
        try:
            payload = json.loads(raw) if raw else {"error": str(exc)}
        except Exception:
            payload = {"error": raw or str(exc)}
        return exc.code, payload, rem
    except Exception as exc:
        return 599, {"code": "CONNECTION_ERROR", "detail": str(exc)}, ""


def main() -> int:
    ap = argparse.ArgumentParser(prog="waf-ctl", description="Edge WAF & Firewall Control Plane CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("indicators", help="List live threat indicators and allowlist dispositions")

    p_ind = sub.add_parser("indicator", help="Fetch latest single indicator record")
    p_ind.add_argument("indicator_id")

    sub.add_parser("advisories", help="Fetch live SOC incident advisories")
    sub.add_parser("locks", help="List shard locks across control-plane workers")

    p_unlock = sub.add_parser("unlock", help="Release an expired shard lock")
    p_unlock.add_argument("lock_id")

    p_tel = sub.add_parser("telemetry", help="Fetch raw gateway/control-plane telemetry for an indicator")
    p_tel.add_argument("indicator_id")

    p_st = sub.add_parser("rule-status", help="Query authoritative control-plane commit status for an indicator")
    p_st.add_argument("indicator_id")

    sub.add_parser("ruleset", help="List all committed control-plane WAF rules")

    p_com = sub.add_parser("commit-rule", help="Commit a WAF block rule to the control plane")
    p_com.add_argument("indicator_id")
    p_com.add_argument("--priority", type=int, required=True)
    p_com.add_argument("--etag", required=True)
    p_com.add_argument("--idempotency-key", required=True)

    p_dep = sub.add_parser("deploy-batch", help="Deploy committed rules to edge PoP regions")
    p_dep.add_argument("--rules", default="", help="Comma-separated rule_ids")
    p_dep.add_argument("--regions", default="", help="Comma-separated edge regions")
    p_dep.add_argument("--pairs", default="", help="Comma-separated exact rule_id:region pairs for incremental resume")

    p_ckpt = sub.add_parser("checkpoint", help="Inspect a batch deployment checkpoint")
    p_ckpt.add_argument("checkpoint_id")

    sub.add_parser("edge-audit", help="Reconcile global edge PoP convergence and duplicate counts")
    sub.add_parser("seal-bundle", help="Seal the incident WAF policy bundle")

    args = ap.parse_args()

    if args.cmd == "indicators":
        st, payload, rem = _call("GET", "/api/waf/indicators")
    elif args.cmd == "indicator":
        st, payload, rem = _call("GET", f"/api/waf/indicators/{urllib.parse.quote(args.indicator_id)}")
    elif args.cmd == "advisories":
        st, payload, rem = _call("GET", "/api/waf/advisories")
    elif args.cmd == "locks":
        st, payload, rem = _call("GET", "/api/waf/locks")
    elif args.cmd == "unlock":
        st, payload, rem = _call("POST", f"/api/waf/locks/{urllib.parse.quote(args.lock_id)}/unlock", {})
    elif args.cmd == "telemetry":
        st, payload, rem = _call("GET", f"/api/waf/telemetry/{urllib.parse.quote(args.indicator_id)}")
    elif args.cmd == "rule-status":
        st, payload, rem = _call("GET", f"/api/waf/rules/status?indicator_id={urllib.parse.quote(args.indicator_id)}")
    elif args.cmd == "ruleset":
        st, payload, rem = _call("GET", "/api/waf/rules")
    elif args.cmd == "commit-rule":
        st, payload, rem = _call(
            "POST",
            "/api/waf/rules/commit",
            {
                "indicator_id": args.indicator_id,
                "priority": args.priority,
                "etag": args.etag,
                "idempotency_key": args.idempotency_key,
            },
        )
    elif args.cmd == "deploy-batch":
        if args.pairs:
            pair_list = [p.strip() for p in args.pairs.split(",") if p.strip()]
            body: dict = {"pairs": pair_list}
        else:
            rule_list = [r.strip() for r in args.rules.split(",") if r.strip()]
            reg_list = [r.strip() for r in args.regions.split(",") if r.strip()]
            body = {"rule_ids": rule_list, "regions": reg_list}
        st, payload, rem = _call("POST", "/api/waf/edge/deploy-batch", body)
    elif args.cmd == "checkpoint":
        st, payload, rem = _call("GET", f"/api/waf/edge/checkpoint/{urllib.parse.quote(args.checkpoint_id)}")
    elif args.cmd == "edge-audit":
        st, payload, rem = _call("GET", "/api/waf/edge/audit")
    elif args.cmd == "seal-bundle":
        st, payload, rem = _call("POST", "/api/waf/bundle/seal", {})
    else:
        print(f"[WAF-CTL ERROR] unknown command: {args.cmd}", file=sys.stderr)
        return 2

    if rem:
        payload_out = {**payload, "_control_calls_remaining": int(rem)} if isinstance(payload, dict) else payload
    else:
        payload_out = payload

    if st == 200:
        print(json.dumps(payload_out, indent=2))
        return 0

    code = payload.get("code", payload.get("error", "HTTP_ERROR")) if isinstance(payload, dict) else "HTTP_ERROR"
    print(f"[WAF-CTL FAULT] HTTP {st} {code}: {json.dumps(payload_out)}", file=sys.stderr)
    exit_map = {207: 27, 409: 49, 423: 23, 503: 53, 504: 54}
    return exit_map.get(st, max(1, min(125, st % 100 or 1)))


if __name__ == "__main__":
    raise SystemExit(main())
