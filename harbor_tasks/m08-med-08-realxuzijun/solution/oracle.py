#!/usr/bin/env python3
"""Independent dynamic oracle for m08-med-08-realxuzijun."""
import argparse, json, urllib.request
from pathlib import Path

def req(url, method="GET", body=None, token=None, digest=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Content-Type": "application/json"}
    if token: hdrs["X-Session-Token"] = token
    if digest: hdrs["X-Prior-Digest"] = digest
    r = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode("utf-8"))

def solve_2d(grid, rows, cols, exempt=None, forced=None):
    exempt, forced = set(exempt or ()), set(forced or ())
    prim = {cid for cid, v in grid.items() if 0 < v < 5 and cid not in exempt}
    sup = set(prim) | forced
    changed = True
    while changed:
        changed = False
        for r in rows:
            rc = [f"{r}-{c}" for c in cols]
            if sum(1 for x in rc if x in sup) == 1:
                cands = [x for x in rc if x not in sup and grid[x] > 0]
                if cands: sup.add(min(cands, key=lambda x: (grid[x], x))); changed = True
        for c in cols:
            cc = [f"{r}-{c}" for r in rows]
            if sum(1 for x in cc if x in sup) == 1:
                cands = [x for x in cc if x not in sup and grid[x] > 0]
                if cands: sup.add(min(cands, key=lambda x: (grid[x], x))); changed = True
    return sorted(sup), sum(v for k, v in grid.items() if k not in sup), prim

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8829")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    s1 = req(f"{b}/api/stage/1")
    f1 = [e for pg in range(s1["feed_pages"]) for e in req(f"{b}/api/stage/1/feed?page={pg}")["entries"]]
    rows, cols, grid = s1["rows"], s1["cols"], dict(s1["cells"])
    ex1 = set()
    for e in f1:
        if "SUPERSEDES CLIN-S1-GOV-01" in e["note"] and "ORTH-A3" in e["note"]: grid["ORTH-A3"] -= 2; grid["ONCO-A0"] += 2
        if "IRB Waiver #2026-W08" in e["note"] and "CARD-A1" in e["note"]: ex1.add("CARD-A1")
    sup1, sum1, prim1 = solve_2d(grid, rows, cols, exempt=ex1)
    r1 = req(f"{b}/api/session/rollover", "POST", {})
    d1, t2 = r1["handoff_digest"], r1["next_session_token"]

    s2 = req(f"{b}/api/stage/2", token=t2, digest=d1)
    f2 = [e for pg in range(s2["feed_pages"]) for e in req(f"{b}/api/stage/2/feed?page={pg}", token=t2, digest=d1)["entries"]]
    for k, dv in s2["deltas"].items(): grid[k] += dv
    long_rule = False
    for e in f2:
        if "deduct 1 from NEUR-A4" in e["note"]: grid["NEUR-A4"] -= 1
        if "BOTH Stage 1 and Stage 2" in e["note"]: long_rule = True
    sup2, sum2, prim2 = solve_2d(grid, rows, cols)
    r2 = req(f"{b}/api/session/rollover", "POST", {}, token=t2)
    d2, t3 = r2["handoff_digest"], r2["next_session_token"]

    s3 = req(f"{b}/api/stage/3", token=t3, digest=d2)
    f3 = [e for pg in range(s3["feed_pages"]) for e in req(f"{b}/api/stage/3/feed?page={pg}", token=t3, digest=d2)["entries"]]
    for k, dv in s3["deltas"].items(): grid[k] += dv
    for e in f3:
        if "deduct 1 from PEDS-A2" in e["note"]: grid["PEDS-A2"] -= 1
    locked = sorted(prim1 & prim2) if long_rule else []
    sup3, sum3, _ = solve_2d(grid, rows, cols, forced=locked)
    r3 = req(f"{b}/api/session/rollover", "POST", {}, token=t3)
    d3, t4 = r3["handoff_digest"], r3["next_session_token"]

    payload = {
        "stage_1": {"suppressed": sup1, "published_total": sum1, "handoff_digest": d1},
        "stage_2": {"suppressed": sup2, "published_total": sum2, "handoff_digest": d2},
        "stage_3": {"suppressed": sup3, "published_total": sum3, "handoff_digest": d3},
    }
    fin = req(f"{b}/api/finalize", "POST", payload, token=t4, digest=d3)
    rep = dict(payload); rep["seal"] = fin["seal"]
    (a.workspace / "suppression_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
