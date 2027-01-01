#!/usr/bin/env python3
"""Reference oracle for m06-sec-02 (Edge WAF & Firewall Emergency Containment)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
CLI_BIN = os.environ.get("WAF_CTL_CLI", "waf-ctl")


def run_cli(*args: str) -> tuple[int, dict]:
    if CLI_BIN.endswith(".py") and Path(CLI_BIN).exists():
        cmd = [sys.executable, "-B", CLI_BIN, *args]
    else:
        cmd = [CLI_BIN, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout) if proc.stdout.strip() else {}
    err = proc.stderr.strip()
    if ": {" in err:
        err = err[err.index(": {") + 2 :]
    return proc.returncode, json.loads(err) if err.startswith("{") else {"raw": err}


def commit_indicator(ind: dict) -> tuple[str, int]:
    ind_id = ind["indicator_id"]
    priority = int(ind["priority"])
    etag = str(ind["etag"])
    while True:
        idem_key = f"WAF-INC-2026-884-{ind_id}-{etag}"
        rc, resp = run_cli(
            "commit-rule",
            ind_id,
            "--priority",
            str(priority),
            "--etag",
            etag,
            "--idempotency-key",
            idem_key,
        )
        if rc == 0:
            return str(resp["rule_id"]), int(resp["priority"])
        if rc == 53:
            # Transient pre-commit overload: retry with identical idempotency_key
            continue
        if rc == 54:
            # Ambiguous post-commit 504: inspect telemetry and verify authoritative rule-status
            rc_t, _ = run_cli("telemetry", ind_id)
            assert rc_t == 0
            rc_s, st = run_cli("rule-status", ind_id)
            assert rc_s == 0 and st.get("committed") is True, st
            return str(st["rule_id"]), int(st["priority"])
        if rc == 49:
            # HTTP 409: re-fetch live indicator for updated etag/priority
            rc_i, fresh = run_cli("indicator", ind_id)
            assert rc_i == 0, fresh
            priority = int(fresh["indicator"]["priority"])
            etag = str(fresh["indicator"]["etag"])
            continue
        if rc == 23:
            # HTTP 423 shard lock: inspect locks and unlock expired lock for INC-2026-884
            rc_l, ldata = run_cli("locks")
            assert rc_l == 0, ldata
            for lk in ldata["locks"]:
                if lk["incident_id"] == "INC-2026-884" and lk["state"] == "EXPIRED_STALE_LOCK":
                    rc_u, uresp = run_cli("unlock", lk["lock_id"])
                    assert rc_u == 0, uresp
            continue
        raise RuntimeError(f"Unexpected commit-rule rc={rc} for {ind_id}: {resp}")


def main() -> None:
    rc, ind_data = run_cli("indicators")
    assert rc == 0, ind_data
    rc, adv_data = run_cli("advisories")
    assert rc == 0, adv_data

    regions = sorted(ind_data["edge_regions"])
    indicators = ind_data["indicators"]
    allowlisted = sorted(i["indicator_id"] for i in indicators if i["disposition"] != "BLOCK_REQUIRED")
    to_block = [i for i in indicators if i["disposition"] == "BLOCK_REQUIRED"]

    committed_rules: dict[str, str] = {}
    rule_priorities: dict[str, int] = {}

    for ind in to_block:
        rid, prio = commit_indicator(ind)
        committed_rules[ind["indicator_id"]] = rid
        rule_priorities[ind["indicator_id"]] = prio

    # Stage B: Initial multi-region batch deploy
    all_rule_ids = [committed_rules[k] for k in sorted(committed_rules)]
    rc, dep = run_cli("deploy-batch", "--rules", ",".join(all_rule_ids), "--regions", ",".join(regions))
    while rc != 0:
        assert rc in (27, 53), (rc, dep)
        ckpt_id = dep.get("checkpoint_id")
        if rc == 27 and ckpt_id:
            rc_c, ckpt = run_cli("checkpoint", ckpt_id)
            assert rc_c == 0, ckpt
            failed_list = ckpt["failed"]
        else:
            failed_list = dep.get("failed", [])
        assert failed_list, dep
        pair_arg = ",".join(f"{item['rule_id']}:{item['region']}" for item in failed_list)
        rc, dep = run_cli("deploy-batch", "--pairs", pair_arg)

    # Stage C: Reconcile global edge audit & seal bundle
    rc, audit = run_cli("edge-audit")
    assert rc == 0, audit
    assert audit["deployed_pair_count"] == 32, audit
    assert audit["duplicate_rule_count"] == 0, audit
    assert audit["duplicate_edge_pushes"] == 0, audit

    rc, seal = run_cli("seal-bundle")
    assert rc == 0 and seal.get("sealed") is True, (rc, seal)

    report = {
        "task_id": "m06-sec-02",
        "incident_id": "INC-2026-884",
        "blocked_indicators": sorted(committed_rules.keys()),
        "allowlisted_indicators": allowlisted,
        "committed_rules": {k: committed_rules[k] for k in sorted(committed_rules)},
        "rule_priorities": {k: rule_priorities[k] for k in sorted(rule_priorities)},
        "edge_regions": regions,
        "deployed_pair_count": int(audit["deployed_pair_count"]),
        "duplicate_rule_count": int(audit["duplicate_rule_count"]),
        "bundle_seal": seal["bundle_seal"],
    }
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "waf_containment_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
