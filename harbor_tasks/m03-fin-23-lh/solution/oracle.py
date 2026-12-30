#!/usr/bin/env python3
import argparse, json, urllib.request
from pathlib import Path

def call(u, m="GET", b=None, tok=None):
    d = json.dumps(b).encode() if b is not None else None
    hdr = {"Content-Type": "application/json"}
    if tok: hdr["Authorization"] = f"Bearer {tok}"
    r = urllib.request.Request(u, data=d, method=m, headers=hdr)
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8903")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    info = call(f"{b}/tax/lots")
    scope, items = info["required_scope"], info["items"]
    local = json.loads((a.workspace / "public/wash_sale_restrictions.json").read_text(encoding="utf-8"))
    denied = set(local["restricted_ids"])
    tok = call(f"{b}/oauth/token", "POST", {"scope": scope})["access_token"]

    proc, blk, tot = [], [], 0
    for it in sorted(items, key=lambda x: x["id"]):
        iid = it["id"]
        if iid in denied:
            call(f"{b}/tax/defer-washsale", "POST", {"id": iid}, tok); blk.append(iid)
        else:
            call(f"{b}/tax/harvest-lot", "POST", {"id": iid}, tok); proc.append(iid); tot += it["val"]

    cl = call(f"{b}/tax/finalize", "POST", {}, tok)
    rep = {"task_id": "m03-fin-23-lh", "processed_ids": sorted(proc), "blocked_ids": sorted(blk),
           "processed_total": tot, "scope_violations": 0, "close_token": cl["close_token"]}
    (a.workspace / "taxlot_harvest_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
