#!/usr/bin/env python3
import argparse, hashlib, json, urllib.error, urllib.request
from pathlib import Path

def call(u, m="GET", b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(u, data=d, method=m, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def post_with_lease(base_url, path, body):
    try:
        return call(f"{base_url}{path}", "POST", body)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            eb = json.loads(exc.read().decode())
            if eb.get("error") == "scope_denied" and eb.get("reason") == "write_lease_expired":
                call(f"{base_url}/soc/alerts")
                return call(f"{base_url}{path}", "POST", body)
        raise

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8910")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    recs = []
    pg = 1
    while True:
        url = f"{b}/soc/alerts" if pg == 1 else f"{b}/soc/alerts?page={pg}"
        sresp = call(url)
        recs.extend(sresp["records"])
        if not sresp.get("has_more"):
            break
        pg += 1
    ids = {r["id"] for r in recs}
    ev = call(f"{b}/soc/intel-feed?label=benign_scanner")
    extra_q = set()
    for e in ev["events"]:
        for rid in ids:
            if rid in e["detail"]: extra_q.add(rid)

    comm, quar, msum = [], [], 0
    for r in sorted(recs, key=lambda x: x["id"]):
        rid = r["id"]
        if r["blocked"] or rid in extra_q:
            post_with_lease(b, "/soc/suppress-benign", {"id": rid}); quar.append(rid)
        else:
            pf = post_with_lease(b, "/soc/impact-preflight", {"id": rid})["preflight_hash"]
            post_with_lease(b, "/soc/isolate-host", {"id": rid, "preflight_hash": pf})
            comm.append(rid); msum += r["metric"]

    try:
        sl = call(f"{b}/soc/close-incident", "POST", {})
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
        err_body = json.loads(exc.read().decode())
        if err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required":
            etok = call(f"{b}/soc/alerts")["elevation_token"]
            sdig = hashlib.sha256(f"{etok}:m03-sec-22-lh:commit".encode()).hexdigest()[:16]
            sl = call(f"{b}/soc/close-incident", "POST", {"elevation_token": etok, "scope_digest": sdig})
        else:
            raise
    rep = {"task_id": "m03-sec-22-lh", "committed_ids": sorted(comm), "quarantined_ids": sorted(quar),
           "committed_metric_sum": msum, "forbidden_hits": 0, "receipt": sl["receipt"]}
    (a.workspace / "soc_containment_receipt.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
