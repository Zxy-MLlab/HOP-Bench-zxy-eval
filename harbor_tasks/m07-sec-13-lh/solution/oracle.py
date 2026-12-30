#!/usr/bin/env python3
"""Reference oracle for m07-sec-13-lh (Zero-Trust mTLS Mesh Policy Publish & Drift Readback)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, args: list[str]) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--base-url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def post_review(policy, roster, snapshot, off_target, previous):
    affected = set(off_target)
    for origin in off_target:
        affected.update(policy["subscribers"].get(origin, []))
    holds = {ns: previous.get(ns, 0) for ns in affected}
    clusters = {c: [0, 0, 0, 0] for c in policy["cluster_limits"]}

    def points(ns):
        return policy["unit_cost"][roster[ns]["tier"]]

    for ns, count in previous.items():
        totals = clusters[roster[ns]["cluster"]]
        totals[0 if ns in holds else 2] += count * points(ns)
    left = policy["capacity"] - sum(v[0] for v in clusters.values())
    tiers = ("critical", "high", "standard")
    for ns in sorted(holds, key=lambda n: (tiers.index(roster[n]["tier"]), n)):
        cluster = roster[ns]["cluster"]
        totals = clusters[cluster]
        unit = points(ns)
        demand = roster[ns]["workloads"] - holds[ns]
        extra = min(demand, left // unit, (policy["cluster_limits"][cluster] - totals[0]) // unit)
        holds[ns] += extra
        totals[0] += extra * unit
        totals[1] += extra * unit
        totals[3] += (demand - extra) * unit
        left -= extra * unit
    return {"posting": snapshot["posting"], "holds": holds, "clusters": clusters}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8998")
    ap.add_argument("--cli-path", default="/usr/local/bin/mesh-pub")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    cli = args.cli_path
    base = args.base_url

    charter = run_cli(cli, base, ["charter"])
    ns_resp = run_cli(cli, base, ["namespaces"])
    bundle = run_cli(cli, base, ["policy-bundle"])

    run_cli(
        cli,
        base,
        [
            "validate-trust",
            "--revision",
            bundle["policy_revision"],
            "--trust-domain",
            bundle["trust_domain"],
            "--sha256",
            bundle["policy_sha256"],
        ],
    )

    ns_ids = [n["namespace_id"] for n in ns_resp["namespaces"]]
    run_cli(
        cli,
        base,
        [
            "compile-plan",
            "--payload",
            json.dumps({"policy_revision": bundle["policy_revision"], "namespace_ids": ns_ids}),
        ],
    )

    run_cli(cli, base, ["apply", "--revision", bundle["policy_revision"]])

    repaired = []
    journal = []
    roster = {r["namespace_id"]: r for r in ns_resp["namespaces"]}
    for _ in range(len(ns_ids) + 1):
        readback = run_cli(cli, base, ["drift-readback"])
        inventory = readback["namespaces"]
        assert set(inventory) == set(ns_ids)
        stale = [ns for ns, row in inventory.items()
                 if row["active_revision"] != bundle["policy_revision"] or row["mtls_mode"] != "STRICT"]
        journal.append(post_review(charter["review_policy"], roster, readback, stale,
                                   journal[-1]["holds"] if journal else {}))
        if not stale:
            break
        ns = stale[0]
        diag = run_cli(cli, base, ["sidecar-diag", "--ns", ns])["diagnostic"]
        run_cli(cli, base, ["resync", "--ns", ns, "--revision", bundle["policy_revision"],
                            "--token", diag["resync_token"]])
        repaired.append(ns)
    else:
        raise RuntimeError("Rollout did not converge")

    hs = run_cli(cli, base, ["handshake-check"])
    assert hs["status"] == "HANDSHAKES_VERIFIED", hs

    gate = run_cli(cli, base, ["signoff-gate"])
    assert gate["gate_passed"] is True, gate

    att_hash = gate["attestation_hash"]
    sealed = run_cli(cli, base, ["seal", "--attestation-hash", att_hash, "--journal", json.dumps(journal)])
    assert sealed["status"] == "SEALED", sealed

    deliverable = {
        "change_request": charter["change_request"],
        "trust_domain": bundle["trust_domain"],
        "policy_revision": bundle["policy_revision"],
        "cipher_suite_profile": bundle["cipher_suite_profile"],
        "resynced_namespaces": sorted(repaired),
        "drift_readback_clean": True,
        "handshakes_verified": True,
        "attestation_hash": att_hash,
        "impact_journal": journal,
        "namespace_revisions": gate["namespace_revisions"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / charter["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
