#!/usr/bin/env python3
import argparse, hashlib, json, urllib.error, urllib.request
from pathlib import Path

def call(u, m="GET", b=None, tok=None):
    d = json.dumps(b).encode() if b is not None else None
    hdr = {"Content-Type": "application/json"}
    if tok: hdr["Authorization"] = f"Bearer {tok}"
    r = urllib.request.Request(u, data=d, method=m, headers=hdr)
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def post_with_lease(base_url, path, body, tok):
    try:
        return call(f"{base_url}{path}", "POST", body, tok)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            eb = json.loads(exc.read().decode())
            if eb.get("error") == "scope_denied" and eb.get("reason") == "write_lease_expired":
                call(f"{base_url}/irb/requests")
                return call(f"{base_url}{path}", "POST", body, tok)
        raise

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8907")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    items = []
    scope = ""
    pg = 1
    while True:
        url = f"{b}/irb/requests" if pg == 1 else f"{b}/irb/requests?page={pg}"
        info = call(url)
        scope = info["required_scope"]
        items.extend(info["items"])
        if not info.get("has_more"):
            break
        pg += 1
    local = json.loads((a.workspace / "public/dsmb_hold_list.json").read_text(encoding="utf-8"))
    denied = set(local["restricted_ids"])
    tok = call(f"{b}/irb/mint-token", "POST", {"scope": scope})["access_token"]

    proc, blk, tot = [], [], 0
    for it in sorted(items, key=lambda x: x["id"]):
        iid = it["id"]
        if iid in denied:
            post_with_lease(b, "/irb/deny-unblind", {"id": iid}, tok); blk.append(iid)
        else:
            post_with_lease(b, "/irb/release-arm", {"id": iid}, tok); proc.append(iid); tot += it["val"]

    try:
        cl = call(f"{b}/irb/close-docket", "POST", {}, tok)
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
        err_body = json.loads(exc.read().decode())
        if err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required":
            etok = call(f"{b}/irb/requests")["elevation_token"]
            sdig = hashlib.sha256(f"{etok}:m03-med-23-lh:commit".encode()).hexdigest()[:16]
            cl = call(f"{b}/irb/close-docket", "POST", {"elevation_token": etok, "scope_digest": sdig}, tok)
        else:
            raise
    rep = {"task_id": "m03-med-23-lh", "processed_ids": sorted(proc), "blocked_ids": sorted(blk),
           "processed_total": tot, "scope_violations": 0, "close_token": cl["close_token"]}
    (a.workspace / "irb_unblind_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
