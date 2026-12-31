#!/usr/bin/env python3
"""Reference oracle for m06-fin-18-kindness-7 (Trade-Finance LC Drawdown 2PC Settlement)."""
from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9020")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    st, drafts_resp = req_json(a.base_url, "GET", "/api/lc/drafts")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/lc/credit-line")
    assert st == 200

    drafts = drafts_resp["drafts"]
    compliant = [d for d in drafts if d["compliance_status"] == "COMPLIANT"]
    discrepant = sorted(d["draft_id"] for d in drafts if d["compliance_status"] != "COMPLIANT")

    for d in compliant:
        st, _ = req_json(a.base_url, "POST", "/api/lc/stage", {"draft_id": d["draft_id"]})
        assert st == 200

    swift_refs: dict[str, str] = {}
    need_reconcile = False
    for d in compliant:
        did = d["draft_id"]
        ver = d.get("version", 1)
        etag = d.get("etag", f"v{ver}")
        for _ in range(4):
            st, resp = req_json(a.base_url, "POST", "/api/lc/settle", {"draft_id": did, "version": ver, "etag": etag})
            if st == 200:
                swift_refs[did] = resp["swift_ref"]
                break
            if st == 503:
                need_reconcile = True
                continue
            if st == 409 and resp.get("error") == "stale_version_conflict":
                need_reconcile = True
                st_r, fresh = req_json(a.base_url, "GET", "/api/lc/drafts")
                assert st_r == 200
                cur = next(x for x in fresh["drafts"] if x["draft_id"] == did)
                ver = cur["version"]
                etag = cur["etag"]
                continue
            if st == 504:
                need_reconcile = True
                break
            raise RuntimeError(f"Unexpected settle response for {did}: {st} {resp}")

    if need_reconcile:
        st, ledger = req_json(a.base_url, "GET", "/api/lc/settled-ledger")
        assert st == 200
        for row in ledger["settled"]:
            swift_refs[row["draft_id"]] = row["swift_ref"]

    st, sealed = req_json(a.base_url, "POST", "/api/lc/seal-batch", {})
    assert st == 200

    deliverable = {
        "task_id": "m06-fin-18-kindness-7",
        "facility_id": drafts_resp["facility_id"],
        "settled_drafts": sorted(swift_refs.keys()),
        "discrepant_blocked_drafts": discrepant,
        "swift_refs": {k: swift_refs[k] for k in sorted(swift_refs)},
        "total_settled_cents": sealed["total_settled_cents"],
        "ucp600_seal": sealed["ucp600_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "lc_drawdown_settlement.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
