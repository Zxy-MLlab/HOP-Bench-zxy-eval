#!/usr/bin/env python3
"""Reference oracle for m01-sec-03-kindness-7 (FW-TB-2026-809).

Drives all 5 rollout waves via the official fw-bucket-cli, maintaining a local
cross-wave ledger for No-Replay retroactive compliance amendments.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cli(cli_path: Path, base_url: str, args: list[str]) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, "-B", str(cli_path), "--url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    err = json.loads(proc.stderr) if proc.stderr.strip() else {"raw": proc.stderr}
    return proc.returncode, err


def compute_targets(
    sample: dict[str, Any],
    rules: dict[str, Any],
    mitigation_cap: int | None,
) -> tuple[int, int]:
    zone = sample["zone"]
    tier = sample["tier"]
    margin = int(rules["safety_margin_krps"][tier])
    zone_rate_cap = int(rules["zone_max_rate_krps"][zone])
    zone_burst_cap = int(rules["zone_max_burst_krps"][zone])
    ratio_pct = int(rules["burst_ratio_cap_pct"][zone])

    rate = min(int(sample["observed_rps_krps"]) + margin, zone_rate_cap)
    if mitigation_cap is not None:
        rate = min(rate, mitigation_cap)
    ratio_burst_cap = (rate * ratio_pct) // 100
    burst = max(40, min(int(sample["peak_burst_krps"]), zone_burst_cap, ratio_burst_cap))
    return rate, burst


def compute_excess(zone: str, prior_rate: int, prior_burst: int, rules: dict[str, Any]) -> int:
    zone_burst_cap = int(rules["zone_max_burst_krps"][zone])
    ratio_pct = int(rules["burst_ratio_cap_pct"][zone])
    new_cap = min(zone_burst_cap, (prior_rate * ratio_pct) // 100)
    return max(0, prior_burst - new_cap)


def main() -> None:
    parser = argparse.ArgumentParser(description="Oracle for m01-sec-03-kindness-7")
    parser.add_argument("--base-url", default="http://127.0.0.1:9011")
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--cli", type=Path, default=Path("/usr/local/bin/fw-bucket-cli"))
    args = parser.parse_args()

    cli = args.cli
    if not cli.exists():
        cli = Path(__file__).resolve().parent.parent / "environment/cli/fw-bucket-cli"

    rc, pol = run_cli(cli, args.base_url, ["policy"])
    assert rc == 0, pol
    rules: dict[str, Any] = pol["policy_rules"]

    rc, gws = run_cli(cli, args.base_url, ["gateways"])
    assert rc == 0, gws

    # Local cross-wave ledger: {wave: {gw_id: {zone, digest, rate, burst}}}
    ledger: dict[int, dict[str, dict[str, Any]]] = {}

    for wave in range(1, int(pol["max_waves"]) + 1):
        rc, tel = run_cli(cli, args.base_url, ["telemetry"])
        assert rc == 0, tel
        samples = tel["samples"]

        rc, ev_resp = run_cli(cli, args.base_url, ["events", "list"])
        assert rc == 0, ev_resp
        events = ev_resp["events"]

        mitigation_caps: dict[str, int] = {}
        pending_amendments: list[dict[str, Any]] = []

        # 1. Acknowledge POLICY_OVERRIDE first so policy_rules and policy_rev update before tuning
        for ev in events:
            if ev["kind"] == "POLICY_OVERRIDE":
                rc, ack = run_cli(cli, args.base_url, ["events", "ack", ev["event_id"]])
                assert rc == 0, ack
                rules = ack["policy_rules"]
                pending_amendments.append(
                    {
                        "event_id": ev["event_id"],
                        "policy_rev": int(rules["policy_rev"]),
                        "source_wave": int(ack["retro_target_wave"]),
                        "gateways": list(ack["retro_gateways"]),
                    }
                )

        # 2. Process DDOS_ALERT, COMPLIANCE_VERIFY, and SENSOR_FAULT events
        for ev in events:
            eid = ev["event_id"]
            kind = ev["kind"]
            if kind == "POLICY_OVERRIDE":
                continue
            if kind == "SENSOR_FAULT":
                fails = 0
                for _ in range(2):
                    rc, err = run_cli(cli, args.base_url, ["events", "ack", eid])
                    assert rc != 0 and err.get("http_status") == 503, err
                    fails += 1
                assert fails == 2
                rc, q = run_cli(cli, args.base_url, ["events", "quarantine", eid])
                assert rc == 0 and q["status"] == "QUARANTINED", q
            elif kind in ("DDOS_ALERT", "COMPLIANCE_VERIFY"):
                rc, ack = run_cli(cli, args.base_url, ["events", "ack", eid])
                assert rc == 0, ack
                if ack.get("mitigation_cap_krps") is not None:
                    mitigation_caps[ev["target_gateway"]] = int(ack["mitigation_cap_krps"])
                while True:
                    rc, pr = run_cli(cli, args.base_url, ["events", "probe", eid])
                    assert rc == 0, pr
                    if pr.get("status") == "DEGRADED":
                        rc, rr = run_cli(cli, args.base_url, ["events", "reroute", eid])
                        assert rc == 0, rr
                        continue
                    if pr.get("final") is True:
                        break

        # 3. Submit retroactive amendments from local ledger
        for am in pending_amendments:
            src_w = am["source_wave"]
            for gw in am["gateways"]:
                rec = ledger[src_w][gw]
                excess = compute_excess(rec["zone"], rec["rate"], rec["burst"], rules)
                rc, a_res = run_cli(
                    cli,
                    args.base_url,
                    [
                        "amend",
                        "--event-id", am["event_id"],
                        "--policy-rev", str(am["policy_rev"]),
                        "--source-wave", str(src_w),
                        "--gateway-id", gw,
                        "--digest", rec["digest"],
                        "--excess-burst", str(excess),
                    ],
                )
                assert rc == 0, a_res

        # 4. Tune all 6 gateways and store Wave ledger locally before closing
        ledger[wave] = {}
        policy_rev = int(rules["policy_rev"])
        for s in samples:
            gid = s["gateway_id"]
            rate, burst = compute_targets(s, rules, mitigation_caps.get(gid))
            rc, t_res = run_cli(
                cli,
                args.base_url,
                ["tune", gid, "--policy-rev", str(policy_rev), "--rate", str(rate), "--burst", str(burst)],
            )
            assert rc == 0, t_res
            ledger[wave][gid] = {
                "zone": s["zone"],
                "digest": s["snapshot_digest"],
                "rate": rate,
                "burst": burst,
            }

        # 5. Close wave; advance if not converged
        rc, cl = run_cli(cli, args.base_url, ["wave", "close"])
        assert rc == 0, cl
        if not cl.get("rollout_converged"):
            rc, adv = run_cli(cli, args.base_url, ["wave", "advance"])
            assert rc == 0, adv

    rc, rdy = run_cli(cli, args.base_url, ["readiness"])
    assert rc == 0 and rdy.get("ready_to_commit") is True, rdy

    args.workspace.mkdir(parents=True, exist_ok=True)
    out_file = args.workspace / "firewall_bucket_plan.json"
    rc, committed = run_cli(cli, args.base_url, ["commit", "--out", str(out_file)])
    assert rc == 0 and committed.get("rollout_converged") is True, committed


if __name__ == "__main__":
    main()
