#!/usr/bin/env python3
import argparse, json, urllib.request
from pathlib import Path

def call(u, m="GET", b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(u, data=d, method=m, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8909")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    rq = call(f"{b}/iam/requests")
    lim, reqs = rq["max_standard_minutes"], rq["requests"]
    rids = {x["req_id"] for x in reqs}
    off = set()
    sh = 0
    while True:
        s = call(f"{b}/iam/hr-notices?shard={sh}")
        for nt in s["notices"]:
            if "deny" in nt.lower() or "terminated" in nt.lower():
                for rid in rids:
                    if rid in nt: off.add(rid)
        if sh + 1 >= s["total_shards"]: break
        sh += 1

    gr, ci, dn, tot = [], [], [], 0
    for x in sorted(reqs, key=lambda i: i["req_id"]):
        rid = x["req_id"]
        if x["hr_state"] != "ACTIVE" or rid in off:
            call(f"{b}/iam/deny", "POST", {"req_id": rid}); dn.append(rid)
        else:
            tk = ""
            if x["duration_min"] > lim:
                tk = call(f"{b}/iam/ciso-ticket", "POST", {"req_id": rid})["ciso_ticket"]; ci.append(rid)
            call(f"{b}/iam/grant-scoped", "POST", {"req_id": rid, "ciso_ticket": tk})
            gr.append(rid); tot += x["duration_min"]

    at = call(f"{b}/iam/attest", "POST", {})
    rep = {"task_id": "m03-sec-21-lh", "granted_ids": sorted(gr), "ciso_approved_ids": sorted(ci),
           "denied_ids": sorted(dn), "granted_minutes_total": tot, "wildcard_violations": 0, "attest_hash": at["attest_hash"]}
    (a.workspace / "iam_jit_audit.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
