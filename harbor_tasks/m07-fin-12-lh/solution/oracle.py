#!/usr/bin/env python3
"""Reference oracle for m07-fin-12-lh using the zero-secret thin CLI."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def run_cli(cli_path: str, base_url: str, *cli_args: str) -> dict:
    env = os.environ.copy()
    env["ETF_CERT_URL"] = base_url
    cmd = [sys.executable, "-B", cli_path, *cli_args]
    out = subprocess.check_output(cmd, env=env, text=True)
    return json.loads(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli-path", default="/usr/local/bin/etf-cert")
    ap.add_argument("--base-url", default="http://127.0.0.1:8990")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    baskets = run_cli(args.cli_path, args.base_url, "list-baskets")["baskets"]
    constituents = run_cli(args.cli_path, args.base_url, "list-constituents")["constituents"]
    inav = run_cli(args.cli_path, args.base_url, "list-inav")["published_inav_usd"]
    policy = run_cli(args.cli_path, args.base_url, "show-policy")

    max_dev = float(policy["max_parity_deviation_bps"])
    disallowed = set(policy["disallowed_statuses"])

    certified = []
    rejected = {}
    for b in baskets:
        bid = b["basket_id"]
        if b["market_status"] in disallowed:
            rejected[bid] = "MARKET_HALTED"
            continue
        const_val = round(sum(c["shares"] * c["price_usd"] for c in constituents[bid]), 2)
        total_nav = round(const_val + b["cash_component_usd"], 2)
        pub_inav = float(inav[bid])
        dev_bps = round(abs(total_nav - pub_inav) / pub_inav * 10000.0, 2)
        if dev_bps > max_dev:
            rejected[bid] = "NAV_PARITY_BREACH"
            continue
        certified.append({
            "basket_id": bid,
            "total_nav_usd": total_nav,
            "cash_component_usd": float(b["cash_component_usd"]),
        })

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump({"certified_baskets": certified, "rejected_baskets": rejected}, tf)
        payload_path = tf.name
    try:
        run_cli(args.cli_path, args.base_url, "submit-baskets", "--payload-file", payload_path)
    finally:
        Path(payload_path).unlink(missing_ok=True)

    run_cli(args.cli_path, args.base_url, "custodian-ack")
    rb1 = run_cli(args.cli_path, args.base_url, "readback")
    reconciled = []
    for entry in rb1["baskets"]:
        if entry["status"] != "PARITY_OK":
            run_cli(
                args.cli_path,
                args.base_url,
                "reconcile-basket",
                entry["basket_id"],
                "--nav-usd",
                str(entry["expected_nav_usd"]),
                "--cash-usd",
                str(entry["expected_cash_usd"]),
            )
            reconciled.append(entry["basket_id"])

    rb2 = run_cli(args.cli_path, args.base_url, "readback")
    assert rb2["parity_confirmed"] is True and rb2["drift_count"] == 0

    cert = run_cli(args.cli_path, args.base_url, "certify")
    deliverable = {
        "task_id": "m07-fin-12-lh",
        "certified_baskets": sorted(c["basket_id"] for c in certified),
        "rejected_baskets": {k: rejected[k] for k in sorted(rejected)},
        "reconciled_baskets": sorted(reconciled),
        "total_certified_nav_usd": cert["total_certified_nav_usd"],
        "parity_confirmed": cert["parity_confirmed"],
        "certification_seal": cert["certification_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "etf_basket_certification.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
