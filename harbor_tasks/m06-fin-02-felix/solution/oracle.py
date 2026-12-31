#!/usr/bin/env python3
"""Reference oracle for m06-fin-02-felix (Corporate Payroll ACH Batch 2PC Recovery)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("ACH_2PC_URL", "http://127.0.0.1:9016")
WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))


def req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def main() -> None:
    st, roster = req("GET", "/api/ach/roster")
    assert st == 200, roster
    st, _funding = req("GET", "/api/ach/funding")
    assert st == 200, _funding

    items = roster["items"]
    frozen = sorted(it["item_id"] for it in items if it["status"] != "ACTIVE")
    traces: dict[str, str] = {}
    need_reconcile = False

    for it in items:
        if it["status"] != "ACTIVE":
            continue
        iid = it["item_id"]
        st, prep = req("POST", "/api/ach/prepare", {"item_id": iid})
        assert st == 200, prep
        res_id = prep["reservation_id"]

        st, comm = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id, "etag": it.get("etag", "v1")})
        if st == 200:
            traces[iid] = comm["trace_no"]
        elif st == 503:
            need_reconcile = True
            st2, comm2 = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id, "etag": it.get("etag", "v1")})
            assert st2 == 200, comm2
            traces[iid] = comm2["trace_no"]
        elif st == 409 and comm.get("error") == "stale_version_conflict":
            need_reconcile = True
            st_r, fresh_roster = req("GET", "/api/ach/roster")
            assert st_r == 200, fresh_roster
            fresh_etag = next(x["etag"] for x in fresh_roster["items"] if x["item_id"] == iid)
            st2, comm2 = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id, "etag": fresh_etag})
            assert st2 == 200, comm2
            traces[iid] = comm2["trace_no"]
        elif st == 504:
            need_reconcile = True
        else:
            raise RuntimeError(f"Unexpected status {st}: {comm}")

    if need_reconcile:
        st_l, ledger = req("GET", "/api/ach/ledger")
        assert st_l == 200, ledger
        for d in ledger["disbursements"]:
            traces[d["item_id"]] = d["trace_no"]

    st, closed = req("POST", "/api/ach/close", {})
    assert st == 200, closed

    out = {
        "task_id": "m06-fin-02-felix",
        "batch_id": roster["batch_id"],
        "settled_items": sorted(traces.keys()),
        "frozen_items": frozen,
        "trace_numbers": {k: traces[k] for k in sorted(traces)},
        "total_cents": closed["total_cents"],
        "nacha_seal": closed["nacha_seal"],
    }
    (WORKSPACE / "ach_payroll_settlement.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
