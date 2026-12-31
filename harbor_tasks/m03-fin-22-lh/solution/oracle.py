#!/usr/bin/env python3
import argparse, json, urllib.request
from pathlib import Path

def call(u, m="GET", b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(u, data=d, method=m, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8902")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    recs = call(f"{b}/margin/positions")["records"]
    ids = {r["id"] for r in recs}
    ev = call(f"{b}/margin/risk-alerts?tier=disputed")
    extra_q = set()
    for e in ev["events"]:
        for rid in ids:
            if rid in e["detail"]: extra_q.add(rid)

    comm, quar, msum = [], [], 0
    for r in sorted(recs, key=lambda x: x["id"]):
        rid = r["id"]
        if r["blocked"] or rid in extra_q:
            call(f"{b}/margin/freeze-position", "POST", {"id": rid}); quar.append(rid)
        else:
            pf = call(f"{b}/margin/preflight", "POST", {"id": rid})["preflight_hash"]
            call(f"{b}/margin/liquidate", "POST", {"id": rid, "preflight_hash": pf})
            comm.append(rid); msum += r["metric"]

    sl = call(f"{b}/margin/close-cycle", "POST", {})
    rep = {"task_id": "m03-fin-22-lh", "committed_ids": sorted(comm), "quarantined_ids": sorted(quar),
           "committed_metric_sum": msum, "forbidden_hits": 0, "receipt": sl["receipt"]}
    (a.workspace / "margin_liquidation_receipt.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
