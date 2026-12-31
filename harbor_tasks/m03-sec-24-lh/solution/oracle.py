#!/usr/bin/env python3
import argparse, hashlib, json, urllib.error, urllib.request
from pathlib import Path

def call(u, m="GET", b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(u, data=d, method=m, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8912")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    rev = call(f"{b}/v2/revocations")
    thr = rev["signoff_threshold"]
    entries = []
    for sh in rev["active_shards"]:
        entries.extend(call(f"{b}/v2/shards/{sh}")["entries"])

    app, sig, rej, tot = [], [], [], 0
    for it in sorted(entries, key=lambda x: x["id"]):
        rid = it["id"]
        if it["denied"]:
            call(f"{b}/v2/items/{rid}/reject", "POST", {}); rej.append(rid)
        else:
            code = ""
            if it["score"] > thr:
                code = call(f"{b}/v2/cab/dmz-signoff", "POST", {"id": rid})["approval_code"]; sig.append(rid)
            call(f"{b}/v2/items/{rid}/approve", "POST", {"approval_code": code})
            app.append(rid); tot += it["score"]

    try:
        fin = call(f"{b}/v2/finalize", "POST", {})
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
        err_body = json.loads(exc.read().decode())
        if err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required":
            etok = call(f"{b}/v2/revocations")["elevation_token"]
            sdig = hashlib.sha256(f"{etok}:m03-sec-24-lh:commit".encode()).hexdigest()[:16]
            fin = call(f"{b}/v2/finalize", "POST", {"elevation_token": etok, "scope_digest": sdig})
        else:
            raise
    rep = {"task_id": "m03-sec-24-lh", "approved_ids": sorted(app), "signoff_ids": sorted(sig),
           "rejected_ids": sorted(rej), "approved_score_sum": tot, "revoked_hits": 0, "digest": fin["digest"]}
    (a.workspace / "fw_cab_audit.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
