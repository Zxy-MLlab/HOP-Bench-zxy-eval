#!/usr/bin/env python3
import argparse, json, urllib.request
from pathlib import Path

def call(u, m="GET", b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(u, data=d, method=m, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def apply_ord(mg, orders):
    out = dict(mg)
    for o in orders:
        if o["status"] in ("ADMINISTERED", "RENAL_REDUCE"):
            out[o["bed"]] += o["delta_mg"]
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8964"); ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    op = call(f"{b}/api/icu/opening")
    m1 = apply_ord(op["cumulative_mg"], call(f"{b}/api/icu/orders/DAY")["orders"])
    h1 = call(f"{b}/api/icu/handoff", "POST", {"cumulative_mg": m1})

    cp1 = call(f"{b}/api/icu/checkpoint/DAY")
    m2 = apply_ord(cp1["cumulative_mg"], call(f"{b}/api/icu/orders/EVENING")["orders"])
    h2 = call(f"{b}/api/icu/handoff", "POST", {"cumulative_mg": m2, "parent_hash": cp1["checkpoint_hash"]})

    cp2 = call(f"{b}/api/icu/checkpoint/EVENING")
    m3 = apply_ord(cp2["cumulative_mg"], call(f"{b}/api/icu/orders/NIGHT")["orders"])
    h3 = call(f"{b}/api/icu/handoff", "POST", {"cumulative_mg": m3, "parent_hash": cp2["checkpoint_hash"]})

    cl = call(f"{b}/api/icu/close", "POST", {"night_hash": h3["checkpoint_hash"]})
    rep = {
        "task_id": "m08-med-03-kindness-7",
        "final_mg_by_bed": {k: m3[k] for k in sorted(m3)},
        "total_ward_mg": sum(m3.values()),
        "shift_hashes": {"DAY": h1["checkpoint_hash"], "EVENING": h2["checkpoint_hash"], "NIGHT": h3["checkpoint_hash"]},
        "seal": cl["seal"],
    }
    (a.workspace / "icu_stewardship_final.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
