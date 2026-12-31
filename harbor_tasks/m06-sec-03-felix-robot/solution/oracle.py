#!/usr/bin/env python3
"""Reference oracle for m06-sec-03-felix-robot (Cloud WAF IP-Blocklist 2PC Propagation Recovery)."""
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
    ap.add_argument("--base-url", default="http://127.0.0.1:9026")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    st, cand_resp = req_json(a.base_url, "GET", "/api/waf/candidates")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/waf/partner-allowlist")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/waf/pop-quorum")
    assert st == 200

    cands = cand_resp["candidates"]
    malicious = [r for r in cands if r["verdict"] == "VERIFIED_MALICIOUS"]
    whitelisted = sorted(r["rule_id"] for r in cands if r["verdict"] != "VERIFIED_MALICIOUS")

    for r in malicious:
        st, _ = req_json(a.base_url, "POST", "/api/waf/stage-rule", {"rule_id": r["rule_id"]})
        assert st == 200

    revs: dict[str, str] = {}
    need_reconcile = False
    for r in malicious:
        rid = r["rule_id"]
        etag = r["etag"]
        for _ in range(4):
            st, resp = req_json(a.base_url, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
            if st == 200:
                revs[rid] = resp["edge_rev"]
                break
            if st == 503:
                need_reconcile = True
                continue
            if st == 504:
                need_reconcile = True
                break
            if st == 409 and resp.get("error") == "stale_version_conflict":
                need_reconcile = True
                st_r, fresh_cands = req_json(a.base_url, "GET", "/api/waf/candidates")
                assert st_r == 200
                etag = next(x["etag"] for x in fresh_cands["candidates"] if x["rule_id"] == rid)
                continue
            raise RuntimeError(f"Unexpected propagate response for {rid}: {st} {resp}")

    if need_reconcile:
        st, active = req_json(a.base_url, "GET", "/api/waf/active-rules")
        assert st == 200
        for row in active["active_rules"]:
            revs[row["rule_id"]] = row["edge_rev"]

    st, snap = req_json(a.base_url, "POST", "/api/waf/commit-snapshot", {})
    assert st == 200

    deliverable = {
        "task_id": "m06-sec-03-felix-robot",
        "policy_set": cand_resp["policy_set"],
        "blocked_rules": sorted(revs.keys()),
        "whitelisted_skipped_rules": whitelisted,
        "edge_revisions": {k: revs[k] for k in sorted(revs)},
        "total_blocked_ips": snap["total_blocked_ips"],
        "waf_snapshot_digest": snap["waf_snapshot_digest"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "waf_blocklist_propagation.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
