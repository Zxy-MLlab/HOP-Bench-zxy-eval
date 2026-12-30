#!/usr/bin/env python3
"""Independent dynamic oracle for m07-sec-12-lh."""
import argparse, json, urllib.request
from pathlib import Path

def req(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode("utf-8"))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8828")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    req(f"{b}/api/manifest?version=1")
    req(f"{b}/api/validate", "POST", {})
    active_ver, cur = 1, 0
    while cur is not None:
        pg = req(f"{b}/api/events?cursor={cur}")
        for ev in pg["events"]:
            if "new_version" in ev: active_ver = ev["new_version"]
            if "active_version" in ev: active_ver = ev["active_version"]
        if pg.get("final"): break
        cur = pg["next_cursor"]

    man = req(f"{b}/api/manifest?version={active_ver}")
    disp = {}
    for it in man["items"]:
        emb = req(f"{b}/api/embargo/{it['embargo_ref']}")["lifted"]
        ptc = req(f"{b}/api/patches/{it['patch_ref']}")["ready"]
        if not emb: st = "HELD_EMBARGO"
        elif not ptc: st = "DEFERRED_PATCH"
        elif it["severity"] == "CRITICAL":
            apr = req(f"{b}/api/approvals/{it['cve']}")["dual_approved"]
            st = "PUBLISHED" if apr else "HOLD_APPROVAL"
        else: st = "PUBLISHED"
        disp[it["cve"]] = st

    payload = {"bundle_id": man["bundle_id"], "manifest_version": active_ver, "dispositions": dict(sorted(disp.items()))}
    req(f"{b}/api/publish", "POST", payload)
    pr = req(f"{b}/api/store/primary")
    stored_disp = pr.get("bundle", {}).get("dispositions", {})
    repaired = sorted(k for k, v in payload["dispositions"].items() if stored_disp.get(k) != v)
    if repaired:
        req(f"{b}/api/publish", "POST", payload)
        pr = req(f"{b}/api/store/primary")
        assert pr.get("bundle", {}).get("dispositions") == payload["dispositions"]

    so = req(f"{b}/api/signoff", "POST", {})
    rep = {"bundle_id": man["bundle_id"], "manifest_version": active_ver, "dispositions": payload["dispositions"], "seal": so["seal"]}
    (a.workspace / "psirt_disclosure_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
