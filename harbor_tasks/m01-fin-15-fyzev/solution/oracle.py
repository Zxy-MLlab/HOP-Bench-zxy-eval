#!/usr/bin/env python3
"""Reference oracle for m01-fin-15-fyzev via the official fx-pool CLI."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

SLA_LIMITS = {"TIER_URGENT": 2, "TIER_STANDARD": 3}


def run_cli(cli: str, sock: str, *args: str) -> tuple[int, dict]:
    cmd = [cli, "--socket", sock, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    raw = proc.stdout.strip() or proc.stderr.strip()
    data = json.loads(raw)
    return proc.returncode, data


def drain_feed_and_reconcile(cli: str, sock: str, branch: str) -> None:
    cursor = 0
    total_count = 0
    total_local = 0
    while True:
        rc, resp = run_cli(cli, sock, "branch-feed", "--branch", branch, "--cursor", str(cursor))
        assert rc == 0, f"branch-feed failed for {branch}: {resp}"
        res = resp["result"]
        for it in res["items"]:
            total_count += 1
            total_local += int(it["delta_local"])
        if not res["has_more"] and int(res["pending_items"]) == 0:
            break
        cursor = int(res["next_cursor"])
    rc, resp = run_cli(
        cli, sock, "branch-reconcile",
        "--branch", branch,
        "--count", str(total_count),
        "--net-local", str(total_local),
    )
    assert rc == 0, f"branch-reconcile failed for {branch}: {resp}"


def drain_confirmations(cli: str, sock: str, quarantined: set[str]) -> None:
    while True:
        rc, resp = run_cli(cli, sock, "confirm-list")
        assert rc == 0, resp
        res = resp["result"]
        open_items = [c for c in res["confirmations"] if c["state"] == "OPEN"]
        if not open_items:
            break
        for cf in open_items:
            cid = cf["confirm_id"]
            sla = cf["sla_tier"]
            while True:
                rc, sresp = run_cli(cli, sock, "confirm-settle", "--confirm-id", cid)
                st = sresp["status"]
                code = sresp["code"]
                if st == 200:
                    break
                if st == 202 and code == "PROCESSING":
                    continue
                if st == 202 and code == "AMBIGUOUS_SETTLEMENT":
                    rc_tx, tx_resp = run_cli(cli, sock, "confirm-tx-status", "--confirm-id", cid)
                    assert rc_tx == 0, tx_resp
                    if tx_resp["result"]["committed"]:
                        break
                    # uncommitted -> resend once
                    continue
                if st == 503 and code == "CORR_UNAVAILABLE":
                    retries = int(sresp["result"]["retries_503"])
                    if retries == SLA_LIMITS[sla]:
                        rc_q, qresp = run_cli(cli, sock, "confirm-quarantine", "--confirm-id", cid)
                        assert rc_q == 0, qresp
                        quarantined.add(cid)
                        break
                    continue
                raise RuntimeError(f"Unexpected confirm-settle response: {sresp}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/fx-pool")
    ap.add_argument("--socket", default="/run/fx-pool/fx_rpc.sock")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    rc, rules = run_cli(args.cli, args.socket, "rules")
    assert rc == 0, rules

    tx_ledger: dict[str, int] = {}
    reversed_ledger: dict[str, int] = {}
    rerouted: dict[str, str] = {}
    quarantined: set[str] = set()
    window_end: dict[str, dict[str, int]] = {}

    while True:
        rc, st_resp = run_cli(args.cli, args.socket, "state")
        assert rc == 0, st_resp
        st = st_resp["result"]
        win = int(st["current_window"])

        # Step 1: Resolve pending reversals using cross-window ledger
        for rev in st["pending_reversals"]:
            tid = rev["transfer_id"]
            amt = tx_ledger[tid]
            rc, rresp = run_cli(args.cli, args.socket, "transfer-reverse", "--transfer-id", tid, "--usd-amount", str(amt))
            assert rc == 0, rresp
            reversed_ledger[tid] = amt

        # Step 2: Recall any credit-limit breaches
        rc, st_resp = run_cli(args.cli, args.socket, "state")
        assert rc == 0, st_resp
        st = st_resp["result"]
        for b in st["branches"]:
            if b["credit_breach_usd"] > 0:
                rc, rresp = run_cli(
                    args.cli, args.socket, "transfer-recall",
                    "--branch", b["branch"],
                    "--usd-amount", str(b["credit_breach_usd"]),
                )
                assert rc == 0, rresp

        # Step 3: Progress open/rerouted branches with feeds first
        rc, st_resp = run_cli(args.cli, args.socket, "state")
        assert rc == 0, st_resp
        st = st_resp["result"]
        for b in st["branches"]:
            if b["status"] != "BLOCKED_NOSTRO" and b["has_window_feed"] and not b["reconciled_this_window"]:
                drain_feed_and_reconcile(args.cli, args.socket, b["branch"])

        # Step 4: Reroute any BLOCKED_NOSTRO branch now that open prerequisites are met, then drain its feed
        rc, st_resp = run_cli(args.cli, args.socket, "state")
        assert rc == 0, st_resp
        st = st_resp["result"]
        for b in st["branches"]:
            if b["status"] == "BLOCKED_NOSTRO":
                backup = b["backup_correspondent"]
                rc, rresp = run_cli(
                    args.cli, args.socket, "branch-reroute",
                    "--branch", b["branch"],
                    "--backup-correspondent", backup,
                )
                assert rc == 0, rresp
                rerouted[b["branch"]] = backup
                if b["has_window_feed"] and not b["reconciled_this_window"]:
                    drain_feed_and_reconcile(args.cli, args.socket, b["branch"])

        # Step 5: Allocate shortfalls to reach effective_target_usd
        rc, st_resp = run_cli(args.cli, args.socket, "state")
        assert rc == 0, st_resp
        st = st_resp["result"]
        for b in st["branches"]:
            shortfall = int(b["effective_target_usd"]) - int(b["funded_usd"])
            if shortfall > 0:
                rc, aresp = run_cli(
                    args.cli, args.socket, "transfer-allocate",
                    "--branch", b["branch"],
                    "--usd-amount", str(shortfall),
                )
                assert rc == 0, aresp
                tx_id = aresp["result"]["transfer_id"]
                tx_ledger[tx_id] = shortfall

        # Step 6: Drain all confirmations (including dynamically spawned children)
        drain_confirmations(args.cli, args.socket, quarantined)

        # Snapshot window-end funded amounts
        rc, st_resp = run_cli(args.cli, args.socket, "state")
        assert rc == 0, st_resp
        st = st_resp["result"]
        window_end[str(win)] = {b["branch"]: int(b["funded_usd"]) for b in st["branches"]}

        # Step 7: Advance window (retrying once on 503 WINDOW_SETTLEMENT_BUSY)
        while True:
            rc, adv = run_cli(args.cli, args.socket, "window-advance")
            if adv["status"] == 503 and adv["code"] == "WINDOW_SETTLEMENT_BUSY":
                continue
            assert rc == 0, f"window-advance failed: {adv}"
            break

        if adv["result"].get("converged"):
            break

    # Step 8: Seal pool & write deliverable
    rc, seal = run_cli(args.cli, args.socket, "pool-seal")
    assert rc == 0, seal

    final_funded = window_end["5"]
    report = {
        "global_pool_cap_usd": 1200000,
        "final_total_funded_usd": sum(final_funded.values()),
        "final_branch_funded_usd": final_funded,
        "window_end_funded_usd": window_end,
        "rerouted_branches": dict(sorted(rerouted.items())),
        "reversed_transfers": dict(sorted(reversed_ledger.items())),
        "quarantined_confirmations": sorted(quarantined),
        "seal_receipt": seal["result"]["seal_receipt"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "fx_liquidity_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
