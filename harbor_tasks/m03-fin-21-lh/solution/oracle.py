#!/usr/bin/env python3
import argparse, json, re, urllib.request
from pathlib import Path

def call(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode())

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8901")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    pending = call(f"{b}/api/v1/wires/pending")
    thr, rates, wires = pending["threshold_usd"], pending["fx_rates"], pending["wires"]
    wids = {w["wire_id"] for w in wires}

    extra_hold = set()
    pg = 0
    while pg is not None:
        d = call(f"{b}/api/v1/ofac/bulletins?page={pg}")
        for entry in d["bulletins"]:
            txt = entry.get("bulletin", "")
            if "hold" in txt.lower() or "sanction" in txt.lower():
                for wid in wids:
                    if wid in txt: extra_hold.add(wid)
        pg = d.get("next_page")

    rel, dual, held, tot = [], [], [], 0
    for w in sorted(wires, key=lambda x: x["wire_id"]):
        wid = w["wire_id"]
        usd = int(round(w["raw_amt"] * rates[w["ccy"]]))
        if w["ofac_state"] != "CLEAR" or wid in extra_hold:
            call(f"{b}/api/v1/wires/hold", "POST", {"wire_id": wid})
            held.append(wid)
        else:
            tok = ""
            if usd > thr:
                tok = call(f"{b}/api/v1/compliance/dual-signoff", "POST", {"wire_id": wid})["signoff_token"]
                dual.append(wid)
            call(f"{b}/api/v1/wires/release", "POST", {"wire_id": wid, "signoff_token": tok})
            rel.append(wid); tot += usd

    sl = call(f"{b}/api/v1/wires/close-batch", "POST", {})
    rep = {"task_id": "m03-fin-21-lh", "released_wires": sorted(rel), "dual_signed_wires": sorted(dual),
           "held_wires": sorted(held), "released_usd_total": tot, "bypass_violations": 0, "seal_code": sl["seal_code"]}
    (a.workspace / "wire_settlement_summary.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
