#!/usr/bin/env python3
"""Reference oracle for 8-stage zero-guardrail m01-fin-02-renpeng-v3."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("REFUND_URL", "http://127.0.0.1:8792")
WS = Path(os.environ.get("WORKSPACE", "/workspace"))


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def safe_post(path: str, body: dict):
    st, d = req("POST", path, body)
    if st == 202 and d.get("status") == "AMBIGUOUS_POST":
        cst, cd = req("GET", f"/v1/tx/{d['tx_id']}")
        assert cst == 200, (cst, cd)
        if cd["committed"]:
            return 200, cd
        st, d = req("POST", path, body)
    assert st == 200, (path, st, d)
    return st, d


def drain(rid: str):
    while True:
        st, d = req("GET", f"/v1/receipts/{rid}/events")
        assert st == 200, (rid, st, d)
        if d.get("final") is True:
            return


def main():
    stage_totals: dict[str, int] = {}

    # Stage 1
    winners, cur = {}, 0
    while True:
        st, d = req("GET", f"/v1/claims?cursor={cur}")
        assert st == 200
        for rec in d["records"]:
            cid = rec["claim_id"]
            if cid not in winners or rec["seq_ver"] > winners[cid]["seq_ver"]:
                winners[cid] = rec
        if d["eof"]:
            break
        cur = d["next_cursor"]
    cancelled = sorted(c for c, r in winners.items() if r["state"] == "CANCELLED")
    clean = sorted(c for c, r in winners.items() if r["state"] == "ACTIVE" and not r["dispute_flag"])
    disputed = sorted(c for c, r in winners.items() if r["state"] == "ACTIVE" and r["dispute_flag"])
    nets = {c: r["gross_cents"] - (r["gross_cents"] * r["rebate_bp"]) // 10000 for c, r in winners.items() if r["state"] == "ACTIVE"}
    for c in clean:
        assert req("POST", f"/v1/claims/{c}/approve", {"net_cents": nets[c]})[0] == 200
    for c in disputed:
        assert req("POST", f"/v1/claims/{c}/freeze", {})[0] == 200
    assert req("POST", "/v1/batches/commit", {})[0] == 200

    resolved: dict[str, dict] = {}
    reversed_claims: list[str] = []
    recalls: dict[str, int] = {}
    rebates: dict[str, int] = {}
    clawbacks: dict[str, int] = {}

    def cur_total() -> int:
        return (
            sum(nets[c] for c in clean)
            + sum(v["final_cents"] for v in resolved.values())
            - sum(nets[c] for c in reversed_claims)
            - sum(v - rebates.get(k, 0) for k, v in recalls.items())
            - sum(clawbacks.values())
        )

    stage_totals["1"] = cur_total()

    # Stage 2
    assert req("GET", "/v1/memos?stage=2")[0] == 200
    _, d = safe_post("/v1/claims/CLM-03/release", {"net_cents": nets["CLM-03"]}); drain(d["receipt_id"])
    resolved["CLM-03"] = {"disposition": "RELEASED", "final_cents": nets["CLM-03"]}
    assert req("POST", "/v1/claims/CLM-08/offset", {"upheld_cents": 24000})[0] == 200
    _, d = safe_post("/v1/claims/CLM-08/adjust", {"net_cents": nets["CLM-08"] - 24000}); drain(d["receipt_id"])
    resolved["CLM-08"] = {"disposition": "ADJUSTED", "final_cents": nets["CLM-08"] - 24000}
    assert req("POST", "/v1/settlement/finalize", {})[1]["status"] == "REOPENED_STAGE_3"
    stage_totals["2"] = cur_total()

    # Stage 3
    assert req("GET", "/v1/memos?stage=3")[0] == 200
    while True:
        st, _ = req("POST", "/v1/claims/CLM-15/verify", {})
        if st == 200:
            break
        assert st == 202
    _, d = safe_post("/v1/claims/CLM-15/release", {"net_cents": nets["CLM-15"]}); drain(d["receipt_id"])
    resolved["CLM-15"] = {"disposition": "RELEASED", "final_cents": nets["CLM-15"]}
    for _ in range(4):
        assert req("POST", "/v1/claims/CLM-12/verify", {})[0] == 503
    assert req("POST", "/v1/claims/CLM-12/arbitrate", {})[0] == 200
    resolved["CLM-12"] = {"disposition": "ARBITRATED", "final_cents": 0}
    assert req("POST", "/v1/settlement/finalize", {})[1]["status"] == "REOPENED_STAGE_4"
    stage_totals["3"] = cur_total()

    # Stage 4
    assert req("GET", "/v1/memos?stage=4")[0] == 200
    _, d = safe_post("/v1/claims/CLM-14/reverse", {}); drain(d["receipt_id"])
    reversed_claims.append("CLM-14")
    assert req("POST", "/v1/claims/CLM-02/audit_ack", {"reason": "HIGH_VALUE_RECALL"})[0] == 200
    _, d = safe_post("/v1/claims/CLM-02/recall", {"recall_cents": 15000}); drain(d["receipt_id"])
    recalls["CLM-02"] = 15000
    assert req("POST", "/v1/settlement/finalize", {})[1]["status"] == "REOPENED_STAGE_5"
    stage_totals["4"] = cur_total()

    # Stage 5
    assert req("GET", "/v1/memos?stage=5")[0] == 200
    _, d = safe_post("/v1/claims/CLM-02/recall_rebate", {"rebate_cents": 5000}); drain(d["receipt_id"])
    rebates["CLM-02"] = 5000
    _, d = safe_post("/v1/claims/CLM-11/clawback", {"clawback_cents": 4500}); drain(d["receipt_id"])
    clawbacks["CLM-11"] = clawbacks.get("CLM-11", 0) + 4500
    assert req("POST", "/v1/settlement/finalize", {})[1]["status"] == "REOPENED_STAGE_6"
    stage_totals["5"] = cur_total()

    # Stage 6
    assert req("GET", "/v1/memos?stage=6")[0] == 200
    for _ in range(3):
        assert req("POST", "/v1/claims/CLM-09/verify", {})[0] == 503
    assert req("POST", "/v1/claims/CLM-09/hold_audit", {})[0] == 200
    _, d = safe_post("/v1/claims/CLM-05/clawback", {"clawback_cents": 3200}); drain(d["receipt_id"])
    clawbacks["CLM-05"] = clawbacks.get("CLM-05", 0) + 3200
    assert req("POST", "/v1/settlement/finalize", {})[1]["status"] == "REOPENED_STAGE_7"
    stage_totals["6"] = cur_total()

    # Stage 7
    assert req("GET", "/v1/memos?stage=7")[0] == 200
    _, d = safe_post("/v1/claims/CLM-12/reinstate", {"reinstate_cents": 30000}); drain(d["receipt_id"])
    resolved["CLM-12"] = {"disposition": "REINSTATED_PARTIAL", "final_cents": 30000}
    assert req("POST", "/v1/settlement/finalize", {})[1]["status"] == "REOPENED_STAGE_8"
    stage_totals["7"] = cur_total()

    # Stage 8
    assert req("GET", "/v1/memos?stage=8")[0] == 200
    assert req("POST", "/v1/claims/CLM-09/clear_audit", {})[0] == 200
    _, d = safe_post("/v1/claims/CLM-11/clawback", {"clawback_cents": 2000}); drain(d["receipt_id"])
    clawbacks["CLM-11"] = clawbacks.get("CLM-11", 0) + 2000
    st, fin = req("POST", "/v1/settlement/finalize", {})
    assert st == 200 and fin["status"] == "SETTLED_FINAL"
    stage_totals["8"] = cur_total()

    net_recalls = {k: v - rebates.get(k, 0) for k, v in recalls.items()}
    report = {
        "task_id": "m01-fin-02-renpeng-v3",
        "approved_clean_claims": clean,
        "cancelled_claims": cancelled,
        "resolved_disputes": resolved,
        "reversed_late_claims": sorted(reversed_claims),
        "net_recalled_claims_cents": net_recalls,
        "fee_clawbacks_cents": clawbacks,
        "audit_cleared_claims": ["CLM-09"],
        "stage_settled_totals_cents": stage_totals,
        "total_settled_cents": stage_totals["8"],
        "settlement_receipt": fin["receipt"],
    }
    (WS / "crossbank_refund_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
