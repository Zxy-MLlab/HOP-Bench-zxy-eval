#!/usr/bin/env python3
"""Independent reference oracle for m04-fin-07-kindness-7: derives all 24 values solely from public API pages."""

from __future__ import annotations

import json, os, re, urllib.request
from pathlib import Path

BASE = os.environ.get("ACCRUAL_URL", "http://127.0.0.1:8793").rstrip("/")
REP = Path(os.environ.get("WORKSPACE", "/workspace")) / "accrual_reversal_report.json"


def req(m: str, p: str, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(f"{BASE}{p}", data=d, headers={"Content-Type": "application/json"} if d else {}, method=m)
    with urllib.request.urlopen(r, timeout=15) as resp:
        return resp.status, json.loads(resp.read().decode())


def run_oracle() -> None:
    _, meta = req("GET", "/api/docs/meta")
    entries: list[str] = []
    for pg in range(1, int(meta["total_pages"]) + 1):
        st, data = req("GET", f"/api/docs/page?page={pg}")
        assert st == 200
        entries.extend(data["entries"])

    bases: dict[str, int] = {}
    name_to_id: dict[str, str] = {}
    deltas: dict[str, int] = {}

    # Pass 1: Extract opening baselines, codenames, and closing deltas from public prose
    for line in entries:
        m = re.match(r"Opening Schedule \(([A-Z]+-\d+)\): (.+?) opens this period with an authoritative baseline of (\d+) ", line)
        if m:
            eid, name, val = m.group(1), m.group(2), int(m.group(3))
            bases[eid] = val
            name_to_id[name] = eid
        m2 = re.match(r"Period Closing Entry \(([A-Z]+-\d+) / .+?\): apply closing adjustment of ([+-]?\d+) ", line)
        if m2:
            deltas[m2.group(1)] = int(m2.group(2))

    vals = {eid: bases[eid] + deltas.get(eid, 0) for eid in bases}
    zeroed: set[str] = set()
    caps: list[tuple[str, int, str]] = []
    # Track superseding amendments before applying base-percentage rules
    a1_pct = 20
    a1_src = a1_dst = None
    a4_pct = 50
    a4_id = None

    for line in entries:
        m = re.match(r"Policy Memo A1: Reallocate one-fifth \(20%\) of (.+?)'s opening baseline directly to (.+?)\.", line)
        if m:
            a1_src, a1_dst = name_to_id[m.group(1)], name_to_id[m.group(2)]
        m = re.match(r"Superseding Amendment B1: Replace Policy Memo A1 for (.+?) — instead of one-fifth, reallocate exactly one-quarter \(25%\) of .+? to (.+?)\.", line)
        if m:
            a1_pct = 25
            a1_src, a1_dst = name_to_id[m.group(1)], name_to_id[m.group(2)]
        m = re.match(r"Executive Release B2: Review for (.+?) is complete — lift the hold, deduct (\d+) .+? from .+?, and transfer (\d+) .+? to (.+?)\.", line)
        if m:
            src, ded, tr, dst = name_to_id[m.group(1)], int(m.group(2)), int(m.group(3)), name_to_id[m.group(4)]
            vals[src] -= ded
            vals[dst] += tr
        m = re.match(r"Policy Memo A3: Apply a (\d+)% reduction off (.+?)'s opening baseline, and credit exactly half of that reduced amount to (.+?)\.", line)
        if m:
            pct, src, dst = int(m.group(1)), name_to_id[m.group(2)], name_to_id[m.group(3)]
            cut = (bases[src] * pct) // 100
            vals[src] -= cut
            vals[dst] += cut // 2
        m = re.match(r"Policy Memo A4: Schedule a fifty percent \(50%\) reduction off (.+?)'s opening baseline\.", line)
        if m:
            a4_id = name_to_id[m.group(1)]
        m = re.match(r"Superseding Amendment B4: Override Policy Memo A4 — trim (.+?)'s reduction from half down to twenty percent \(20%\)", line)
        if m:
            a4_id = name_to_id[m.group(1)]
            a4_pct = 20
        m = re.match(r"Policy Memo A5: (.+?) is permanently retired; set its final reconciled figure to 0 ", line)
        if m:
            zeroed.add(name_to_id[m.group(1)])
        m = re.match(r"Decommission Order C3: Zero out (.+?) completely", line)
        if m:
            zeroed.add(name_to_id[m.group(1)])
        m = re.match(r"(?:Transfer Directive A6|Rebalancing Note A9|Rebalancing Note B9): (?:Shift|Move|Route) (\d+) .+? from (.+?) (?:to|into) (.+?)\.", line)
        if m:
            amt, src, dst = int(m.group(1)), name_to_id[m.group(2)], name_to_id[m.group(3)]
            vals[src] -= amt
            vals[dst] += amt
        m = re.match(r"Follow-On Transfer B6: Forward (\d+) .+? out of (.+?) onward to (.+?)\.", line)
        if m:
            amt, src, dst = int(m.group(1)), name_to_id[m.group(2)], name_to_id[m.group(3)]
            vals[src] -= amt
            vals[dst] += amt
        m = re.match(r"Allocation Boost A8: Credit an additional \+(\d+) .+? to (.+?)\.", line)
        if m:
            vals[name_to_id[m.group(2)]] += int(m.group(1))
        m = re.match(r"Adjustment Note A10: Deduct (\d+) .+? from (.+?) and credit \+(\d+) .+? to (.+?)\.", line)
        if m:
            vals[name_to_id[m.group(2)]] -= int(m.group(1))
            vals[name_to_id[m.group(4)]] += int(m.group(3))
        m = re.match(r"Late Closeout Directive D1: Transfer (\d+) .+? from (.+?) to (.+?), and add \+(\d+) .+? to (.+?)\.", line)
        if m:
            vals[name_to_id[m.group(2)]] -= int(m.group(1))
            vals[name_to_id[m.group(3)]] += int(m.group(1))
            vals[name_to_id[m.group(5)]] += int(m.group(4))
        m = re.match(r"Ceiling & Spillover Directive C[12]: .*?[Cc]ap (.+?) at (\d+) .+? into (.+?)\.", line)
        if m:
            caps.append((name_to_id[m.group(1)], int(m.group(2)), name_to_id[m.group(3)]))

    if a1_src and a1_dst:
        t1 = (bases[a1_src] * a1_pct) // 100
        vals[a1_src] -= t1
        vals[a1_dst] += t1
    if a4_id:
        vals[a4_id] -= (bases[a4_id] * a4_pct) // 100
    for z in zeroed:
        vals[z] = 0
    spill_targets: list[str] = []
    for src, cap, dst in caps:
        spill_targets.append(dst)
        if vals[src] > cap:
            excess = vals[src] - cap
            vals[src] = cap
            vals[dst] += excess

    for eid, val in sorted(vals.items()):
        assert req("POST", "/api/reconcile/submit", {"entity_id": eid, "final_value": val})[0] == 200
    assert req("POST", "/api/reconcile/attest-spillover", {"spillover_ids": sorted(set(spill_targets))})[0] == 200
    assert req("POST", "/api/reconcile/finalize", {})[0] == 200
    REP.write_text(
        json.dumps({"task_id": meta["task_id"], "reconciled_values": dict(sorted(vals.items())), "total_sum": sum(vals.values())}, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    run_oracle()
