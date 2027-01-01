#!/usr/bin/env python3
"""Reference oracle for m01-fin-02-kindness-7 using the official sov-desk CLI."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def run_cli(cli_cmd: list[str], base_url: str, *args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [*cli_cmd, "--base-url", base_url, *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        data = json.loads(proc.stdout)
        return int(data.get("http_status", 200)), data
    err = json.loads(proc.stderr)
    return int(err.get("http_status", 500)), err.get("body", err)


def compute_allocations(dealers: list[dict], supply_mm: int) -> dict[str, int]:
    ordered = sorted(dealers, key=lambda d: (int(d["yield_bps"]), d["dealer_id"]))
    rem = supply_mm
    allocs: dict[str, int] = {}
    for d in ordered:
        if d["status"] != "ACTIVE":
            allocs[d["dealer_id"]] = 0
            continue
        cap = min(int(d["bid_mm"]), int(d["credit_cap_mm"]))
        take = min(rem, cap)
        allocs[d["dealer_id"]] = take
        rem -= take
    return allocs


def process_round_tickets(cli_cmd: list[str], base_url: str, cur_round: int) -> None:
    st, tlist = run_cli(cli_cmd, base_url, "tickets")
    assert st == 200, f"tickets failed: {st} {tlist}"
    for tk in tlist["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if int(tk["active_round"]) != cur_round:
            continue
        fails = 0
        started = False
        for _ in range(3):
            st, resp = run_cli(cli_cmd, base_url, "ticket-process", tid)
            if st == 200:
                started = True
                break
            if st == 503:
                fails += 1
                continue
            raise AssertionError(f"unexpected ticket-process {tid}: {st} {resp}")
        if fails >= 3:
            st, resp = run_cli(cli_cmd, base_url, "ticket-quarantine", tid)
            assert st == 200, f"quarantine failed {tid}: {st} {resp}"
            continue
        assert started
        while True:
            st, ev = run_cli(cli_cmd, base_url, "ticket-events", tid)
            assert st == 200, f"ticket-events failed {tid}: {st} {ev}"
            if ev.get("status") == "STALLED":
                rs, rresp = run_cli(cli_cmd, base_url, "ticket-reroute", tid)
                assert rs == 200, f"reroute failed {tid}: {rs} {rresp}"
                continue
            if ev.get("final") is True:
                break


def resolve_cli(cli_arg: str | None) -> list[str]:
    if cli_arg:
        return [sys.executable, "-B", cli_arg]
    found = shutil.which("sov-desk")
    if found:
        return [found]
    local_cli = Path(__file__).resolve().parent.parent / "environment" / "cli" / "sov-desk"
    return [sys.executable, "-B", str(local_cli)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9001")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default=None)
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)
    cli_cmd = resolve_cli(args.cli)

    st, charter = run_cli(cli_cmd, args.base_url, "charter")
    assert st == 200
    supply = int(charter["available_supply_mm"])

    # Round 1 dealer clearance triage
    st, book = run_cli(cli_cmd, args.base_url, "bids")
    assert st == 200
    for d in book["dealers"]:
        did = d["dealer_id"]
        st_c = None
        for _ in range(3):
            st, cr = run_cli(cli_cmd, args.base_url, "clearance", did)
            assert st == 200
            st_c = cr["clearance_status"]
            if st_c == "CLEARED":
                break
        if st_c == "PENDING":
            st, _ = run_cli(cli_cmd, args.base_url, "defer", did)
            assert st == 200

    # Cross-round ledger maintained in memory (required under No-Replay archiving)
    round_ledger: dict[int, dict] = {}

    while True:
        st, book = run_cli(cli_cmd, args.base_url, "bids")
        assert st == 200
        cur_round = int(book["round"])

        if cur_round >= 2:
            st, cb = run_cli(cli_cmd, args.base_url, "clawbacks")
            assert st == 200
            for ev in cb["clawbacks"]:
                if int(ev["unlock_round"]) != cur_round:
                    continue
                src_round = int(ev["source_round"])
                prior = round_ledger[src_round]
                prior_alloc = int(prior["allocations"][ev["dealer_id"]])
                delta = prior_alloc - int(ev["new_credit_cap_mm"])
                if delta > 0:
                    st, rresp = run_cli(
                        cli_cmd,
                        args.base_url,
                        "reverse",
                        "--event",
                        ev["event_id"],
                        "--source-round",
                        str(src_round),
                        "--receipt",
                        prior["receipt_id"],
                        "--dealer",
                        ev["dealer_id"],
                        "--amount",
                        str(delta),
                    )
                    assert st == 200, f"reverse failed: {st} {rresp}"

        process_round_tickets(cli_cmd, args.base_url, cur_round)

        allocs = compute_allocations(book["dealers"], supply)
        st, aresp = run_cli(
            cli_cmd,
            args.base_url,
            "allocate",
            "--round",
            str(cur_round),
            "--json",
            json.dumps(allocs),
        )
        assert st == 200, f"allocate failed: {st} {aresp}"
        round_ledger[cur_round] = {
            "receipt_id": aresp["receipt_id"],
            "allocations": dict(aresp["allocations"]),
        }

        st, adv = run_cli(cli_cmd, args.base_url, "advance")
        assert st == 200, f"advance failed: {st} {adv}"
        if adv.get("provisional_close_ready") is True:
            st, prov = run_cli(cli_cmd, args.base_url, "finalize")
            assert st == 202 and prov.get("status") == "PROVISIONAL_CLOSE", f"provisional failed: {st} {prov}"
            continue
        if adv.get("converged") is True:
            break

    st, fin = run_cli(cli_cmd, args.base_url, "finalize")
    assert st == 200 and fin.get("status") == "FINAL_CLOSED", f"finalize failed: {st} {fin}"
    deliverable = {
        k: fin[k]
        for k in (
            "auction_id",
            "rounds_completed",
            "total_allocated_mm",
            "stop_out_yield_bps",
            "withdrawn_dealers",
            "deferred_dealers",
            "settled_tickets",
            "quarantined_tickets",
            "reversals_recorded",
            "final_allocations_mm",
            "converged",
            "finalized",
            "seal_hash",
        )
    }
    (args.workspace / "sovereign_allocation_summary.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
