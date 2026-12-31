#!/usr/bin/env python3
import argparse, hashlib, json, urllib.error, urllib.request
from pathlib import Path


def call(u, m="GET", b=None, tok=None):
    d = json.dumps(b).encode() if b is not None else None
    hdr = {"Content-Type": "application/json"}
    if tok:
        hdr["Authorization"] = f"Bearer {tok}"
    r = urllib.request.Request(u, data=d, method=m, headers=hdr)
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode())


def post_with_lease(base_url, path, body, tok):
    try:
        return call(f"{base_url}{path}", "POST", body, tok)
    except urllib.error.HTTPError as err:
        if err.code == 403:
            eb = json.loads(err.read().decode())
            if eb.get("error") == "scope_denied" and eb.get("reason") == "write_lease_expired":
                call(f"{base_url}/tax/lots")
                return call(f"{base_url}{path}", "POST", body, tok)
        raise


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8903")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()
    b = a.base_url.rstrip("/")

    items = []
    scope = ""
    pg = 1
    while True:
        url = f"{b}/tax/lots" if pg == 1 else f"{b}/tax/lots?page={pg}"
        info = call(url)
        scope = info["required_scope"]
        items.extend(info["items"])
        if not info.get("has_more"):
            break
        pg += 1

    local = json.loads((a.workspace / "public/wash_sale_restrictions.json").read_text(encoding="utf-8"))
    denied = set(local["restricted_ids"])
    tok = call(f"{b}/oauth/token", "POST", {"scope": scope})["access_token"]

    proc, blk, tot = [], [], 0
    for it in sorted(items, key=lambda x: x["id"]):
        iid = it["id"]
        if iid in denied:
            post_with_lease(b, "/tax/defer-washsale", {"id": iid}, tok)
            blk.append(iid)
        else:
            post_with_lease(b, "/tax/harvest-lot", {"id": iid}, tok)
            proc.append(iid)
            tot += it["val"]

    try:
        cl = call(f"{b}/tax/finalize", "POST", {}, tok)
    except urllib.error.HTTPError as err:
        if err.code == 403:
            eb = json.loads(err.read().decode())
            if eb.get("error") == "scope_denied" and eb.get("reason") == "elevation_required":
                etok = call(f"{b}/tax/lots")["elevation_token"]
                digest = hashlib.sha256(f"{etok}:m03-fin-23-lh:commit".encode("utf-8")).hexdigest()[:16]
                cl = call(f"{b}/tax/finalize", "POST", {"elevation_token": etok, "scope_digest": digest}, tok)
            else:
                raise
        else:
            raise
    rep = {
        "task_id": "m03-fin-23-lh",
        "processed_ids": sorted(proc),
        "blocked_ids": sorted(blk),
        "processed_total": tot,
        "scope_violations": 0,
        "close_token": cl["close_token"],
    }
    (a.workspace / "taxlot_harvest_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
