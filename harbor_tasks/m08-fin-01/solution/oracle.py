#!/usr/bin/env python3
"""Independent dynamic oracle for m08-fin-01."""
import argparse, json, urllib.request
from pathlib import Path

def call(url: str, method: str = "GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))

def apply_events(bals: dict, events: list) -> dict:
    out = dict(bals)
    for e in events:
        if e["kind"] in ("SETTLED", "VALUE_DATE_BREAK_REVERSAL"):
            out[e["acct"]] += e["delta_usd"]
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8961")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    # Shift 1: TOKYO
    op = call(f"{b}/api/nostro/opening")
    ev1 = call(f"{b}/api/nostro/shift/TOKYO")["events"]
    b1 = apply_events(op["opening_balances_usd"], ev1)
    h1 = call(f"{b}/api/nostro/handoff", "POST", {"balances_usd": b1})

    # Shift 2: LONDON (reload persisted checkpoint after work wipe)
    cp1 = call(f"{b}/api/nostro/checkpoint/TOKYO")
    ev2 = call(f"{b}/api/nostro/shift/LONDON")["events"]
    b2 = apply_events(cp1["balances_usd"], ev2)
    h2 = call(f"{b}/api/nostro/handoff", "POST", {"balances_usd": b2, "parent_digest": cp1["digest"]})

    # Shift 3: NEW_YORK (reload persisted checkpoint after work wipe)
    cp2 = call(f"{b}/api/nostro/checkpoint/LONDON")
    ev3 = call(f"{b}/api/nostro/shift/NEW_YORK")["events"]
    b3 = apply_events(cp2["balances_usd"], ev3)
    h3 = call(f"{b}/api/nostro/handoff", "POST", {"balances_usd": b3, "parent_digest": cp2["digest"]})

    fin = call(f"{b}/api/nostro/finalize", "POST", {"final_digest": h3["digest"]})
    rep = {
        "task_id": "m08-fin-01",
        "final_balances_usd": {k: b3[k] for k in sorted(b3)},
        "global_net_usd": sum(b3.values()),
        "shift_digests": {"TOKYO": h1["digest"], "LONDON": h2["digest"], "NEW_YORK": h3["digest"]},
        "seal": fin["seal"],
    }
    (a.workspace / "nostro_eod_reconciliation.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
