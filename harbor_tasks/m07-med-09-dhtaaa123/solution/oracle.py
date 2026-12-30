#!/usr/bin/env python3
"""Independent dynamic oracle for m07-med-09-dhtaaa123."""
import argparse, json, urllib.error, urllib.request
from pathlib import Path

def req(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp: return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read().decode("utf-8"))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8827")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    _, bul = req(f"{b}/api/bulletins")
    bul_exclude = {}
    for n in bul.get("bulletins", []):
        if "R-802" in n.get("note", "") and "COH-08" in n.get("note", ""):
            bul_exclude.setdefault("COH-08", set()).add("R-802")
    _, src = req(f"{b}/api/sources")
    expected, etags = {}, {}
    for coh, items in sorted(src["cohorts"].items()):
        cur_items = sorted(x for x in items if x not in bul_exclude.get(coh, set()))
        req(f"{b}/api/drafts", "POST", {"cohort": coh, "items": cur_items})
        st, vr = req(f"{b}/api/validate", "POST", {"cohort": coh})
        if st == 422 and vr.get("withdrawn_items"):
            cur_items = sorted(x for x in cur_items if x not in vr["withdrawn_items"])
            req(f"{b}/api/drafts", "POST", {"cohort": coh, "items": cur_items})
            st, vr = req(f"{b}/api/validate", "POST", {"cohort": coh})
            assert st == 200
        expected[coh] = cur_items; etags[coh] = vr["validation_etag"]
        st, _ = req(f"{b}/api/publish", "POST", {"cohort": coh, "etag": etags[coh]})
        assert st == 200

    rcpts, cur = [], 0
    while cur is not None:
        _, pg = req(f"{b}/api/receipts?cursor={cur}")
        rcpts.extend(pg["receipts"])
        if pg.get("final"): break
        cur = pg["next_cursor"]

    _, rb = req(f"{b}/api/store/readback")
    repaired = []
    for coh, exp_items in sorted(expected.items()):
        if rb["index"].get(coh) != exp_items:
            st, _ = req(f"{b}/api/publish", "POST", {"cohort": coh, "etag": etags[coh]})
            assert st == 200
            repaired.append(coh)
    if repaired:
        _, rb = req(f"{b}/api/store/readback")
        assert rb["index"] == expected

    _, sub = req(f"{b}/api/submit", "POST", {})
    rep = {"index": rb["index"], "receipt_count": len(rcpts), "seal": sub["seal"]}
    (a.workspace / "outcome_index_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
