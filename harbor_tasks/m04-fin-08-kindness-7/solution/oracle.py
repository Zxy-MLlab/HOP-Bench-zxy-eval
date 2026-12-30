#!/usr/bin/env python3
"""Independent dynamic prose-parsing oracle for m04-fin-08-kindness-7 (zero hardcoded answers)."""

import argparse
import json
import re
import urllib.request
from pathlib import Path


def req(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8822")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()
    b = a.base_url.rstrip("/")

    meta = req(f"{b}/api/docs/meta")
    all_lines = []
    for pg in range(1, meta["total_pages"] + 1):
        all_lines.extend(req(f"{b}/api/docs/page?page={pg}")["entries"])

    open_vals, vals, name_to_id = {}, {}, {}
    retired, spill_receivers = set(), []
    a4_target = None
    b4_pct = None
    ceils = []

    re_open = re.compile(r"Opening Schedule \(([A-Z]+-\d+)\): (.+?) opens this period with an authoritative baseline of (\d+)")
    re_a1 = re.compile(r"Policy Memo A1: Reallocate one-fifth \(20%\) of (.+?)'s opening baseline directly to (.+?)\.")
    re_a3 = re.compile(r"Policy Memo A3: Apply a (\d+)% reduction off (.+?)'s opening baseline, and credit exactly half of that reduced amount to (.+?)\.")
    re_a4 = re.compile(r"Policy Memo A4: Schedule a fifty percent \(50%\) reduction off (.+?)'s opening baseline\.")
    re_a5 = re.compile(r"Policy Memo A5: (.+?) is permanently retired")
    re_a6 = re.compile(r"Transfer Directive A6: Shift (\d+) \S+ from (.+?) to (.+?)\.")
    re_b6 = re.compile(r"Follow-On Transfer B6: Forward (\d+) \S+ out of (.+?) onward to (.+?)\.")
    re_b2 = re.compile(r"Executive Release B2: Review for (.+?) is complete — lift the hold, deduct (\d+) \S+ from .+?, and transfer (\d+) \S+ of that amount to (.+?)\.")
    re_a8 = re.compile(r"Allocation Boost A8: Credit an additional \+(\d+) \S+ to (.+?)\.")
    re_b4 = re.compile(r"Superseding Directive B4: Supersede Policy Memo A4 for (.+?) — apply a (\d+)% reduction")
    re_ceil = re.compile(r"Ceiling Rule C\d+: Cap (.+?) at (\d+) \S+; any excess above \d+ \S+ spills over directly into (.+?)\.")
    re_cls = re.compile(r"Period Closing Entry \(([A-Z]+-\d+) / .+?\): apply closing adjustment of ([+-]\d+)")

    for line in all_lines:
        if m := re_open.search(line):
            eid, nm, v = m.group(1), m.group(2), int(m.group(3))
            open_vals[eid] = v; vals[eid] = v; name_to_id[nm] = eid

    for line in all_lines:
        if m := re_a1.search(line):
            s, d = name_to_id[m.group(1)], name_to_id[m.group(2)]
            amt = open_vals[s] // 5; vals[s] -= amt; vals[d] += amt
        elif m := re_a3.search(line):
            pct, s, d = int(m.group(1)), name_to_id[m.group(2)], name_to_id[m.group(3)]
            amt = (open_vals[s] * pct) // 100; vals[s] -= amt; vals[d] += amt // 2
        elif m := re_a4.search(line):
            a4_target = name_to_id[m.group(1)]
        elif m := re_a5.search(line):
            retired.add(name_to_id[m.group(1)])
        elif m := re_a6.search(line):
            amt, s, d = int(m.group(1)), name_to_id[m.group(2)], name_to_id[m.group(3)]
            vals[s] -= amt; vals[d] += amt
        elif m := re_b6.search(line):
            amt, s, d = int(m.group(1)), name_to_id[m.group(2)], name_to_id[m.group(3)]
            vals[s] -= amt; vals[d] += amt
        elif m := re_b2.search(line):
            s, ded, xfer, d = name_to_id[m.group(1)], int(m.group(2)), int(m.group(3)), name_to_id[m.group(4)]
            vals[s] -= ded; vals[d] += xfer
        elif m := re_a8.search(line):
            amt, t = int(m.group(1)), name_to_id[m.group(2)]
            vals[t] += amt
        elif m := re_b4.search(line):
            a4_target, b4_pct = name_to_id[m.group(1)], int(m.group(2))
        elif m := re_ceil.search(line):
            ceils.append((name_to_id[m.group(1)], int(m.group(2)), name_to_id[m.group(3)]))
        elif m := re_cls.search(line):
            eid, dlt = m.group(1), int(m.group(2))
            vals[eid] += dlt

    if a4_target:
        pct = b4_pct if b4_pct is not None else 50
        vals[a4_target] -= (open_vals[a4_target] * pct) // 100
    for s, cap, d in ceils:
        if vals[s] > cap:
            vals[d] += vals[s] - cap; vals[s] = cap; spill_receivers.append(d)
    for r in retired:
        vals[r] = 0

    for eid, v in sorted(vals.items()):
        req(f"{b}/api/reconcile/submit", "POST", {"entity_id": eid, "final_value": v})
    att_ids = sorted(set(spill_receivers)) if "spillover_receivers" == "spillover_receivers" else sorted(retired)
    req(f"{b}/api/reconcile/attest-spillover", "POST", {"entity_ids": att_ids})
    if False:
        req(f"{b}/api/reconcile/summary")
    req(f"{b}/api/reconcile/finalize", "POST", {})

    rep = {"task_id": "m04-fin-08-kindness-7", "reconciled_values": dict(sorted(vals.items())), "total_sum": sum(vals.values())}
    (a.workspace / "tiered_fee_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
