#!/usr/bin/env python3
"""Reference oracle solver for m08-fin-05-kindness-7."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

APPLICABLE = {"VM_CALL_POSTED", "COLLATERAL_HAIRCUT_ADJ", "SUBSTITUTION_RELEASE"}


def get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def apply_events(balances: dict[str, int], events: list[dict]) -> dict[str, int]:
    out = dict(balances)
    for ev in events:
        if ev["event_type"] in APPLICABLE:
            out[ev["account"]] += int(ev["delta_usd"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8976")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    # Session 1: ASIA
    opening = get_json(f"{base}/opening")
    asia_ev = get_json(f"{base}/session/ASIA")
    asia_bal = apply_events(opening["opening_margin_usd"], asia_ev["events"])
    asia_ho = post_json(f"{base}/handoff", {"margin_usd": asia_bal})

    # Session 2: LONDON (reload ASIA checkpoint after /workspace/work wipe & /opening lock)
    asia_cp = get_json(f"{base}/checkpoint/ASIA")
    london_ev = get_json(f"{base}/session/LONDON")
    london_bal = apply_events(asia_cp["margin_usd"], london_ev["events"])
    london_ho = post_json(
        f"{base}/handoff",
        {"margin_usd": london_bal, "parent_digest": asia_cp["digest"]},
    )

    # Session 3: NY (reload LONDON checkpoint)
    london_cp = get_json(f"{base}/checkpoint/LONDON")
    ny_ev = get_json(f"{base}/session/NY")
    ny_bal = apply_events(london_cp["margin_usd"], ny_ev["events"])
    ny_ho = post_json(
        f"{base}/handoff",
        {"margin_usd": ny_bal, "parent_digest": london_cp["digest"]},
    )

    # Finalize rollover
    fin = post_json(f"{base}/finalize", {"final_digest": ny_ho["digest"]})
    im_floors = london_cp["im_floor_usd"]
    shortfall = sorted(k for k, v in ny_bal.items() if v < im_floors[k])

    deliverable = {
        "task_id": "m08-fin-05-kindness-7",
        "final_margin_usd": ny_bal,
        "total_posted_margin_usd": sum(ny_bal.values()),
        "shortfall_accounts": shortfall,
        "session_digests": {
            "ASIA": asia_ho["digest"],
            "LONDON": london_ho["digest"],
            "NY": ny_ho["digest"],
        },
        "rollover_seal": fin["rollover_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "margin_rollover_settlement.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
