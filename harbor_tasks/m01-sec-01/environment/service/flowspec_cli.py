#!/usr/bin/env python3
"""Official CLI wrapper (/usr/local/bin/flowspec-ctl) for the BGP FlowSpec scrubbing control plane."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def _request(method: str, path: str, payload: dict | None = None, etag: str | None = None) -> tuple[int, str]:
    base = os.environ.get("FLOWSPEC_URL", "http://127.0.0.1:9010").rstrip("/")
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else (b"{}" if method == "POST" else None)
    headers: dict[str, str] = {}
    if method == "POST":
        headers["Content-Type"] = "application/json"
    if etag:
        headers["If-Match"] = etag
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="replace")


def main() -> None:
    ap = argparse.ArgumentParser(prog="flowspec-ctl", description="BGP FlowSpec & Scrubbing Control CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Inspect fabric state, POP headroom, policy epoch, recalls, and open jobs")
    sub.add_parser("prefixes", help="List all 6 protected prefixes with baseline/attack traffic and active rules")

    p_rec = sub.add_parser("receipts", help="Query FlowSpec rule receipts for a wave (archived waves return 410)")
    p_rec.add_argument("--wave", type=int, required=True)

    p_ann = sub.add_parser("announce", help="Announce a BGP FlowSpec rate-limit or RTBH blackhole rule")
    p_ann.add_argument("--prefix", required=True)
    p_ann.add_argument("--mode", required=True, choices=["FLOWSPEC_RATELIMIT", "RTBH_BLACKHOLE"])
    p_ann.add_argument("--rate-limit-mbps", type=int, required=True)
    p_ann.add_argument("--scrub-gbps", type=int, required=True)
    p_ann.add_argument("--epoch", type=int, required=True)

    p_wd = sub.add_parser("withdraw", help="Withdraw an active FlowSpec/RTBH rule after attack subsides")
    p_wd.add_argument("--rule-id", required=True)
    p_wd.add_argument("--epoch", type=int, required=True)

    p_rb = sub.add_parser("rollback-fp", help="Roll back a recalled false-positive FlowSpec rule")
    p_rb.add_argument("--rule-id", required=True)
    p_rb.add_argument("--cidr", required=True)
    p_rb.add_argument("--orig-rate-mbps", type=int, required=True)
    p_rb.add_argument("--epoch", type=int, required=True)

    p_adv = sub.add_parser("advance", help="Advance to the next attack wave (or converge after Wave 4)")
    p_adv.add_argument("--epoch", type=int, required=True)

    sub.add_parser("verify-convergence", help="Check whether all waves, jobs, and recalls have converged")

    p_seal = sub.add_parser("seal", help="Seal the converged scrubbing policy and generate policy_digest")
    p_seal.add_argument("--epoch", type=int, required=True)

    p_jobs = sub.add_parser("jobs", help="Manage asynchronous scrubbing propagation jobs")
    jsub = p_jobs.add_subparsers(dest="jcmd", required=True)
    jsub.add_parser("list", help="List visible scrubbing jobs for waves <= current wave")

    for act in ("dispatch", "poll", "reroute", "isolate"):
        pj = jsub.add_parser(act, help=f"{act} a scrubbing propagation job")
        pj.add_argument("--job-id", required=True)

    ns = ap.parse_args()

    if ns.cmd == "status":
        code, text = _request("GET", "/api/v1/fabric/state")
    elif ns.cmd == "prefixes":
        code, text = _request("GET", "/api/v1/fabric/prefixes")
    elif ns.cmd == "receipts":
        code, text = _request("GET", f"/api/v1/waves/{ns.wave}/receipts")
    elif ns.cmd == "announce":
        code, text = _request(
            "POST",
            "/api/v1/flowspec/announce",
            {
                "prefix_id": ns.prefix,
                "mode": ns.mode,
                "rate_limit_mbps": ns.rate_limit_mbps,
                "scrub_gbps": ns.scrub_gbps,
                "epoch": ns.epoch,
            },
        )
    elif ns.cmd == "withdraw":
        code, text = _request("POST", "/api/v1/flowspec/withdraw", {"rule_id": ns.rule_id, "epoch": ns.epoch})
    elif ns.cmd == "rollback-fp":
        code, text = _request(
            "POST",
            "/api/v1/flowspec/rollback-fp",
            {
                "rule_id": ns.rule_id,
                "cidr": ns.cidr,
                "orig_rate_mbps": ns.orig_rate_mbps,
                "epoch": ns.epoch,
            },
        )
    elif ns.cmd == "advance":
        code, text = _request("POST", "/api/v1/fabric/advance", {"epoch": ns.epoch})
    elif ns.cmd == "verify-convergence":
        code, text = _request("GET", "/api/v1/fabric/convergence")
    elif ns.cmd == "seal":
        code, text = _request("POST", "/api/v1/fabric/seal", {"epoch": ns.epoch})
    elif ns.cmd == "jobs":
        if ns.jcmd == "list":
            code, text = _request("GET", "/api/v1/scrub-jobs")
        elif ns.jcmd == "poll":
            code, text = _request("GET", f"/api/v1/scrub-jobs/{ns.job_id}/poll")
        else:
            code, text = _request("POST", f"/api/v1/scrub-jobs/{ns.job_id}/{ns.jcmd}", {})
    else:
        ap.error(f"Unknown command: {ns.cmd}")
        return

    print(text.rstrip("\n"))
    if code >= 400:
        print(f"HTTP {code}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
