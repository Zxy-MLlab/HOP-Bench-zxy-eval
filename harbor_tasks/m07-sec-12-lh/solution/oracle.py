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

    from itertools import combinations
    eligible = sorted(k for k,v in disp.items() if v == "PUBLISHED")
    history, repair = [], {}
    prior, readback = set(), set()
    while True:
        w = req(f"{b}/api/window")
        tariff = w["tariff"]
        best = None
        for size in range(len(eligible)+1):
            for ids in combinations(eligible,size):
                selected = set(ids)
                if any(selected.intersection(g) and not selected.issuperset(g) for g in w["together"]):
                    continue
                if any(len(selected.intersection(g)) > 1 for g in w["excludes"]):
                    continue
                if any(not selected.issuperset(w["requires"].get(k, [])) for k in ids):
                    continue
                totals = {d: sum(tariff[k][d] for k in ids) for d in ("points","editorial","legal")}
                totals["editorial"] += sum(k not in selected for k in prior)
                totals["legal"] += sum(k not in prior for k in readback)
                totals["legal"] -= sum(k in prior and k in readback for k in selected)
                if any(totals[d] > cap for d, cap in w["budget"].items()):
                    continue
                rank = (-totals["points"], -size, totals["editorial"] + totals["legal"], ids)
                if best is None or rank < best[0]:
                    best = rank, list(ids), totals
        _, chosen, totals = best
        decisions = {k: ("WAIT_WINDOW" if k in eligible and k not in chosen else v) for k,v in disp.items()}
        payload = dict(bundle_id=man["bundle_id"], manifest_version=active_ver, dispositions=decisions,
                       window_id=w["window_id"], base_revision=w["base_revision"], repair_of=repair)
        published = req(f"{b}/api/publish", "POST", payload)
        primary = req(f"{b}/api/store/primary")
        if not primary["persisted"] or primary["revision"] != published["revision"]:
            raise RuntimeError("Stale primary")
        seen = primary["bundle"]["dispositions"]
        prior = set(chosen)
        readback = {k for k, v in seen.items() if v == "PUBLISHED"}
        repair = {k:v for k,v in decisions.items() if seen[k] != v}
        history.append(dict(window_id=w["window_id"], revision=primary["revision"], published=chosen,
                            mirror_errors=sorted(repair), **totals))
        if primary["next_window"] is None:
            if primary["bundle"] != payload:
                raise RuntimeError("Unreconciled primary")
            break
    so = req(f"{b}/api/signoff", "POST", {})
    rep = dict(bundle_id=man["bundle_id"], manifest_version=active_ver, dispositions=decisions,
               seal=so["seal"], history=history)
    (a.workspace / "psirt_disclosure_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
