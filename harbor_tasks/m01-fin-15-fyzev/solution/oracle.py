#!/usr/bin/env python3
"""Independent dynamic multi-round convergence oracle for m01-fin-15-fyzev."""

import argparse
import json
import urllib.request
from pathlib import Path


def req(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8811")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()
    b = a.base_url.rstrip("/")

    verified_cache = {}
    while True:
        reg = req(f"{b}/api/register")
        rem = reg["remaining"]
        for it in reg["items"]:
            if rem <= 0:
                break
            aid = it["app_id"]
            if it["clawed_back"] or it["deferred"]:
                continue
            need = it["requested"] - it["allocated"]
            if need <= 0:
                continue
            if aid not in verified_cache:
                v = req(f"{b}/api/items/{aid}/verify")["status"]
                if v == "PENDING":
                    req(f"{b}/api/items/{aid}/defer", "POST", {})
                    verified_cache[aid] = "DEFERRED"
                    continue
                verified_cache[aid] = v
            if verified_cache[aid] != "VERIFIED":
                continue
            give = min(need, rem)
            req(f"{b}/api/items/{aid}/allocate", "POST", {"amount": give})
            rem -= give
        adv = req(f"{b}/api/round/advance", "POST", {})
        if adv.get("converged"):
            break

    fin = req(f"{b}/api/register/finalize", "POST", {})
    reg = req(f"{b}/api/register")
    allocated = {it["app_id"]: it["allocated"] for it in reg["items"] if it["allocated"] > 0}
    clawed = sorted(it["app_id"] for it in reg["items"] if it["clawed_back"])
    deferred = sorted(it["app_id"] for it in reg["items"] if it["deferred"])
    rep = {
        "pool_cap": reg["pool_cap"],
        "total_allocated": reg["total_allocated"],
        "allocated": dict(sorted(allocated.items())),
        "clawed_back": clawed,
        "deferred": deferred,
        "receipt": fin["receipt"],
    }
    (a.workspace / "wire_allocation_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
