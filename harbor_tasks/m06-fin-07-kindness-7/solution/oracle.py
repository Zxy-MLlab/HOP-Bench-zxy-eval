#!/usr/bin/env python3
"""Independent dynamic 2PC oracle for m06-fin-07-kindness-7."""

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path


def req(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8825")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()
    b = a.base_url.rstrip("/")

    man = json.loads((a.workspace / "public" / "manifest.json").read_text(encoding="utf-8"))
    _, bul = req(f"{b}/api/bulletins")
    overrides = bul["fee_overrides_pct"]

    _, res_list = req(f"{b}/api/reservations")
    aborted = []
    for r in res_list["reservations"]:
        if r["status"] == "RESERVED":
            req(f"{b}/api/reservations/{r['res_id']}/abort", "POST", {})
            aborted.append(r["res_id"])

    held = []
    settled = {}
    for it in man["items"]:
        iid = it["item_id"]
        if it["frozen"]:
            req(f"{b}/api/items/{iid}/hold", "POST", {})
            held.append(iid)
            continue
        pct = overrides.get(iid, it["fee_pct"])
        rev = 1
        while True:
            st, resp = req(f"{b}/api/reservations", "POST", {"item_id": iid, "fee_pct": pct, "rev": rev})
            if st == 200:
                rid = resp["res_id"]
                break
            elif st in (423, 503):
                continue
            elif st == 409:
                _, live = req(f"{b}/api/items/{iid}")
                pct, rev = live["fee_pct"], live["rev"]
            else:
                raise RuntimeError(f"Reserve failed {st}: {resp}")
        while True:
            cst, cresp = req(f"{b}/api/reservations/{rid}/commit", "POST", {})
            if cst == 200:
                break
            elif cst == 504:
                _, lk = req(f"{b}/api/reservations/{rid}")
                if lk["status"] == "COMMITTED":
                    break
            else:
                raise RuntimeError(f"Commit failed {cst}: {cresp}")
        fee = (it["gross"] * pct) // 100
        settled[iid] = {"gross": it["gross"], "fee_pct": pct, "fee": fee, "net": it["gross"] - fee}

    _, fn = req(f"{b}/api/batch/finalize", "POST", {})
    rep = {
        "batch_id": man["batch_id"],
        "settled_count": len(settled),
        "held_count": len(held),
        "held_items": sorted(held),
        "aborted_orphans": sorted(aborted),
        "total_gross": sum(v["gross"] for v in settled.values()),
        "total_fee": sum(v["fee"] for v in settled.values()),
        "total_net": sum(v["net"] for v in settled.values()),
        "settled_items": dict(sorted(settled.items())),
        "seal": fn["seal"],
    }
    (a.workspace / "clearing_correction_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
