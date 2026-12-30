#!/usr/bin/env python3
"""Reference oracle for 6-stage zero-guardrail 5-dealer m01-fin-13-dhtaaa123-v3."""
from __future__ import annotations
import json, os, statistics, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("CURVE_URL", "http://127.0.0.1:8798")
WS = Path(os.environ.get("WORKSPACE", "/workspace"))
DEALERS = ("PD-NORTH", "PD-EAST", "PD-WEST", "PD-SOUTH", "PD-CENTRAL")
TENORS = ("3M", "1Y", "2Y", "5Y", "10Y", "30Y")
SLA_503 = {"PRIMARY": 4, "SECONDARY": 3, "REGIONAL": 2}


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def calc(books):
    med = {t: int(statistics.median(sorted(books[(d, t)] for d in DEALERS))) for t in TENORS}
    sp = {"2Y-10Y": med["10Y"] - med["2Y"], "2Y-30Y": med["30Y"] - med["2Y"], "3M-10Y": med["10Y"] - med["3M"]}
    inv = sorted(k for k, v in sp.items() if v < 0)
    return med, sp, inv


def handle_flagged(items, books, quarantined, confirmed_slow):
    for c in items:
        vm = c["verify_mode"]
        if vm == "DIRECT":
            books[(c["dealer"], c["tenor"])] = c["yield_bp"]
        elif vm == "POISON_OUTLIER":
            need = SLA_503[c["sla_tier"]]
            for _ in range(need):
                assert req("POST", f"/quotes/{c['quote_id']}/revalidate", {})[0] == 503
            assert req("POST", f"/quotes/{c['quote_id']}/quarantine", {})[0] == 200
            quarantined.append(c["quote_id"])
        elif vm == "SLOW_CONFIRM":
            while True:
                st, r = req("POST", f"/quotes/{c['quote_id']}/revalidate", {})
                if st == 200 and r.get("status") == "CONFIRMED":
                    books[(c["dealer"], c["tenor"])] = r["yield_bp"]
                    confirmed_slow.append(c["quote_id"])
                    break
                assert st == 202


def submit_stage(path: str, stage_no: int, med: dict, inv: list):
    payload = {"medians_bp": med, "inverted_spreads": inv}
    st, r = req("POST", path, payload)
    if st == 202 and r.get("status") == "AMBIGUOUS_REGISTER":
        stx, tx = req("GET", f"/register/tx_status?stage={stage_no}")
        assert stx == 200
        if not tx["committed"]:
            st2, r2 = req("POST", path, payload)
            assert st2 == 200, (st2, r2)
            return r2
        return tx
    assert st == 200, (st, r)
    return r


def main():
    books, seqs, cur = {}, {}, 0
    history_books = {}
    inv_hist = {}
    quarantined, confirmed_slow = [], []

    # Stage 1
    while True:
        st, d = req("GET", f"/stream/quotes?cursor={cur}")
        assert st == 200
        for ln in d["lines"]:
            q = json.loads(ln)
            if q["stale"]: continue
            key = (q["dealer"], q["tenor"])
            if key not in seqs or q["ts_seq"] > seqs[key]:
                seqs[key] = q["ts_seq"]; books[key] = q["yield_bp"]
        if d["eof"]: break
        cur = d["next_cursor"]
    history_books[1] = dict(books)
    m1, _, i1 = calc(books); inv_hist["1"] = i1
    submit_stage("/register/snapshot", 1, m1, i1)

    # Stage 2
    st, c2 = req("GET", "/stream/corrections"); assert st == 200
    handle_flagged(c2["corrections"], books, quarantined, confirmed_slow)
    history_books[2] = dict(books)
    m2, _, i2 = calc(books); inv_hist["2"] = i2
    submit_stage("/register/reconcile", 2, m2, i2)

    # Stage 3
    st, s3 = req("GET", "/stream/auction_close"); assert st == 200
    for r in s3["revisions"]: books[(r["dealer"], r["tenor"])] = r["yield_bp"]
    handle_flagged(s3.get("flagged_quotes", []), books, quarantined, confirmed_slow)
    history_books[3] = dict(books)
    m3, _, i3 = calc(books); inv_hist["3"] = i3
    submit_stage("/register/reconcile_auction", 3, m3, i3)

    # Stage 4
    st, s4 = req("GET", "/stream/repo_fix"); assert st == 200
    for r in s4["revisions"]: books[(r["dealer"], r["tenor"])] = r["yield_bp"]
    handle_flagged(s4.get("flagged_quotes", []), books, quarantined, confirmed_slow)
    history_books[4] = dict(books)
    m4, _, i4 = calc(books); inv_hist["4"] = i4
    submit_stage("/register/reconcile_repo", 4, m4, i4)

    # Stage 5
    st, s5 = req("GET", "/stream/fed_omo"); assert st == 200
    for r in s5["revisions"]: books[(r["dealer"], r["tenor"])] = r["yield_bp"]
    handle_flagged(s5.get("flagged_quotes", []), books, quarantined, confirmed_slow)
    history_books[5] = dict(books)
    m5, _, i5 = calc(books); inv_hist["5"] = i5
    submit_stage("/register/reconcile_omo", 5, m5, i5)

    # Stage 6
    st, s6 = req("GET", "/stream/late_retraction"); assert st == 200
    for ev in s6["events"]:
        if ev["action"] == "REVERT_TO_STAGE":
            books[(ev["dealer"], ev["tenor"])] = history_books[ev["target_stage"]][(ev["dealer"], ev["tenor"])]
        elif ev["action"] == "UPDATE":
            books[(ev["dealer"], ev["tenor"])] = ev["yield_bp"]
    m6, sp6, i6 = calc(books); inv_hist["6"] = i6
    while True:
        st, vc = req("POST", "/register/verify_close", {})
        if st == 200 and vc.get("ready"): break
        assert st == 202
    fin = submit_stage("/register/seal", 6, m6, i6)
    assert fin["status"] == "SEALED"

    rep = {
        "task_id": "m01-fin-13-dhtaaa123-v3",
        "quarantined_quotes": sorted(quarantined),
        "confirmed_slow_quotes": sorted(confirmed_slow),
        "stage_inverted_history": inv_hist,
        "final_medians_bp": m6,
        "final_spreads_bp": sp6,
        "final_inverted_spreads": i6,
        "register_seal": fin["seal"],
    }
    (WS / "yield_curve_report.json").write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
