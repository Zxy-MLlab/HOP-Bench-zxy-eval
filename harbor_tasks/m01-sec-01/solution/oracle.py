#!/usr/bin/env python3
"""Reference oracle for m01-sec-01 (Multi-POP BGP FlowSpec & RTBH Async Scrubbing Control Plane)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SLA_RETRIES = {"P1_EDGE": 4, "P2_TRANSIT": 3, "P3_PEER": 2}


def run_ctl(cli: str, base_url: str | None, args: list[str], allow_fail: bool = False) -> tuple[int, dict]:
    env = os.environ.copy()
    if base_url:
        env["FLOWSPEC_URL"] = base_url
    cmd = [sys.executable, "-B", cli] + args if cli.endswith(".py") else [cli] + args
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    data = json.loads(proc.stdout) if proc.stdout.strip() else {}
    if proc.returncode != 0 and not allow_fail:
        raise RuntimeError(f"flowspec-ctl {args} failed ({proc.returncode}): {proc.stdout} {proc.stderr}")
    return proc.returncode, data


def drain_wave_jobs(cli: str, base_url: str | None, wave: int) -> None:
    while True:
        _, jl = run_ctl(cli, base_url, ["jobs", "list"])
        wave_open = [
            j for j in jl["jobs"] if j["wave"] == wave and j["status"] not in ("PROPAGATED", "ISOLATED")
        ]
        if not wave_open:
            break
        for job in wave_open:
            jid = job["job_id"]
            sla = job["sla_tier"]
            req_retries = SLA_RETRIES[sla]
            fails = 0
            started = False
            while fails < req_retries:
                rc, resp = run_ctl(cli, base_url, ["jobs", "dispatch", "--job-id", jid], allow_fail=True)
                if rc == 0:
                    started = True
                    break
                if resp.get("error") == "upstream_scrub_unavailable":
                    fails += 1
                    continue
                raise RuntimeError(f"Unexpected dispatch error for {jid}: {resp}")
            if not started and fails == req_retries:
                run_ctl(cli, base_url, ["jobs", "isolate", "--job-id", jid])
                continue
            while True:
                _, poll = run_ctl(cli, base_url, ["jobs", "poll", "--job-id", jid])
                if poll.get("status") == "STALLED":
                    run_ctl(cli, base_url, ["jobs", "reroute", "--job-id", jid])
                    continue
                if poll.get("final") is True:
                    break
        # Check if any primary job could have spawned a child; only re-list if wave had SPAWN_CHILD potential
        if wave not in (2, 4):
            break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/flowspec-ctl")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    ledger: dict[str, dict] = {}

    for wave in (1, 2, 3, 4):
        _, st = run_ctl(args.cli, args.base_url, ["status"])
        epoch = int(st["policy_epoch"])
        _, pfx_resp = run_ctl(args.cli, args.base_url, ["prefixes"])

        # 1. Roll back any pending false-positive recalls BEFORE announcing new rules
        rolled_back_now: set[str] = set()
        for rec in st.get("false_positive_recalls", []):
            if rec["status"] == "PENDING":
                rid = rec["rule_id"]
                info = ledger[rid]
                _, rb = run_ctl(
                    args.cli,
                    args.base_url,
                    [
                        "rollback-fp",
                        "--rule-id", rid,
                        "--cidr", info["cidr"],
                        "--orig-rate-mbps", str(info["rate_limit_mbps"]),
                        "--epoch", str(epoch),
                    ],
                )
                epoch = int(rb["policy_epoch"])
                rolled_back_now.add(rid)

        # 2. Withdraw subsided rules
        for p in pfx_resp["prefixes"]:
            if p["state"] == "SUBSIDED_NEEDS_WITHDRAW" and p["active_rule_id"] and p["active_rule_id"] not in rolled_back_now:
                _, wd = run_ctl(
                    args.cli,
                    args.base_url,
                    ["withdraw", "--rule-id", p["active_rule_id"], "--epoch", str(epoch)],
                )
                epoch = int(wd["policy_epoch"])

        # 3. Announce mitigations for unmitigated attacks (handling 412 policy_epoch_drift)
        for p in pfx_resp["prefixes"]:
            if p["state"] != "UNMITIGATED_ATTACK":
                continue
            atk = int(p["attack_gbps"])
            base = int(p["baseline_gbps"])
            headroom = int(p["pop_remaining_headroom_gbps"])
            if atk > headroom and p["service_tier"] != "CRITICAL":
                mode, rate_mbps, scrub_gbps = "RTBH_BLACKHOLE", 0, 0
            else:
                mode, rate_mbps, scrub_gbps = "FLOWSPEC_RATELIMIT", base * 1000, atk - base

            while True:
                rc, ann = run_ctl(
                    args.cli,
                    args.base_url,
                    [
                        "announce",
                        "--prefix", p["prefix_id"],
                        "--mode", mode,
                        "--rate-limit-mbps", str(rate_mbps),
                        "--scrub-gbps", str(scrub_gbps),
                        "--epoch", str(epoch),
                    ],
                    allow_fail=True,
                )
                if rc == 0:
                    epoch = int(ann["policy_epoch"])
                    ledger[ann["rule_id"]] = {
                        "cidr": ann["cidr"],
                        "rate_limit_mbps": int(ann["rate_limit_mbps"]),
                    }
                    break
                if ann.get("error") == "policy_epoch_drift":
                    _, refreshed = run_ctl(args.cli, args.base_url, ["status"])
                    epoch = int(refreshed["policy_epoch"])
                    continue
                raise RuntimeError(f"Announce failed: {ann}")

        # 4. Drain all async scrubbing jobs for this wave
        drain_wave_jobs(args.cli, args.base_url, wave)

        # 5. Advance wave (retrying transient_busy 503)
        while True:
            rc, adv = run_ctl(args.cli, args.base_url, ["advance", "--epoch", str(epoch)], allow_fail=True)
            if rc == 0:
                epoch = int(adv["policy_epoch"])
                break
            if adv.get("error") == "transient_busy" and adv.get("retryable"):
                continue
            raise RuntimeError(f"Advance failed at wave {wave}: {adv}")

    # 6. Verify convergence and seal
    _, chk = run_ctl(args.cli, args.base_url, ["verify-convergence"])
    assert chk.get("ready_to_seal") is True, f"Not ready to seal: {chk}"
    _, sealed = run_ctl(args.cli, args.base_url, ["seal", "--epoch", str(epoch)])

    args.workspace.mkdir(parents=True, exist_ok=True)
    out_path = args.workspace / "bgp_mitigation_report.json"
    out_path.write_text(json.dumps(sealed, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
