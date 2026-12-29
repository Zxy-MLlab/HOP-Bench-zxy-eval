#!/usr/bin/env python3
"""Reference oracle for m06-fin-04-felix-robot (Equity DRIP 2PC Settlement)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
CLI = os.environ.get("DRIP_2PC_CLI", "drip-2pc")


def cli(*args: str) -> tuple[int, dict]:
    cmd = [CLI, *args]
    p = subprocess.run(cmd, capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def main() -> None:
    rc, holders_data = cli("list-holders")
    assert rc == 0, holders_data
    rc, nav_data = cli("quote-nav")
    assert rc == 0, nav_data

    holders = holders_data["holders"]
    tax_hold = sorted(h["account_id"] for h in holders if h["status"] != "ELIGIBLE")
    allocations: dict[str, float] = {}

    for h in holders:
        if h["status"] != "ELIGIBLE":
            continue
        aid = h["account_id"]
        rc, stg = cli("stage", aid)
        assert rc == 0, stg

        rc, alloc = cli("allocate", aid)
        if rc == 0:
            allocations[aid] = alloc["shares"]
        elif rc == 53:
            rc2, alloc2 = cli("allocate", aid)
            assert rc2 == 0, alloc2
            allocations[aid] = alloc2["shares"]
        elif rc == 54:
            rc2, led = cli("ledger")
            assert rc2 == 0, led
            by_id = {x["account_id"]: x["shares"] for x in led["allocations"]}
            allocations[aid] = by_id[aid]
        else:
            raise RuntimeError(f"Unexpected exit {rc}: {alloc}")

    rc, fin = cli("finalize")
    assert rc == 0, fin

    out = {
        "task_id": "m06-fin-04-felix-robot",
        "ticker": nav_data["ticker"],
        "nav_usd": nav_data["nav_usd"],
        "allocated_accounts": sorted(allocations.keys()),
        "tax_hold_accounts": tax_hold,
        "share_allocations": {k: allocations[k] for k in sorted(allocations)},
        "total_shares": fin["total_shares"],
        "attestation": fin["attestation"],
    }
    (WORKSPACE / "drip_reinvestment_summary.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
