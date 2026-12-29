#!/usr/bin/env python3
"""Reference oracle for m06-fin-14-dhtaaa123 (Chargeback Refund 2PC Engine)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("CBK_2PC_URL", "http://127.0.0.1:9018")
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
    st, cases_data = req("GET", "/api/cbk/cases")
    assert st == 200, cases_data
    st, resv = req("GET", "/api/cbk/reserve")
    assert st == 200, resv

    cases = cases_data["cases"]
    disputed = sorted(c["case_id"] for c in cases if c["status"] != "APPROVED")
    arns: dict[str, str] = {}

    for c in cases:
        if c["status"] != "APPROVED":
            continue
        cid = c["case_id"]
        st, hold = req("POST", "/api/cbk/hold", {"case_id": cid})
        assert st == 200, hold
        tok = hold["hold_token"]

        st, ref = req("POST", "/api/cbk/refund", {"case_id": cid, "hold_token": tok})
        if st == 200:
            arns[cid] = ref["arn_code"]
        elif st == 503:
            st2, ref2 = req("POST", "/api/cbk/refund", {"case_id": cid, "hold_token": tok})
            assert st2 == 200, ref2
            arns[cid] = ref2["arn_code"]
        elif st == 504:
            st2, led = req("GET", "/api/cbk/refunds")
            assert st2 == 200, led
            by_id = {r["case_id"]: r["arn_code"] for r in led["refunds"]}
            arns[cid] = by_id[cid]
        else:
            raise RuntimeError(f"Unexpected status {st}: {ref}")

    st, sealed = req("POST", "/api/cbk/seal", {})
    assert st == 200, sealed

    out = {
        "task_id": "m06-fin-14-dhtaaa123",
        "acquirer_bin": resv["acquirer_bin"],
        "refunded_cases": sorted(arns.keys()),
        "disputed_cases": disputed,
        "arn_codes": {k: arns[k] for k in sorted(arns)},
        "total_refund_cents": sealed["total_refund_cents"],
        "network_digest": sealed["network_digest"],
    }
    (WORKSPACE / "chargeback_refund_manifest.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
