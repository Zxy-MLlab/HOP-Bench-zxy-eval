#!/usr/bin/env python3
"""Reference oracle for 8-stage M01-D6 epoch/etag drift m01-fin-18-renpeng."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

WS = Path(os.environ.get("WORKSPACE", "/workspace"))
CLI_BIN = os.environ.get("REFUND_CLI_BIN") or shutil.which("refund-desk") or str(
    Path(__file__).resolve().parents[1] / "environment" / "cli" / "refund-desk"
)


def cli(*args: str) -> tuple[int, dict]:
    cmd = [sys.executable, "-IB", CLI_BIN, *args] if CLI_BIN.endswith("refund-desk") else [CLI_BIN, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=os.environ.copy())
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    err = json.loads(proc.stderr)
    return int(err["http_status"]), err.get("body") or err


def safe_post_cli(args: list[str]) -> tuple[int, dict]:
    st, d = cli(*args)
    if st == 202 and d.get("status") == "AMBIGUOUS_POST":
        cst, cd = cli("tx", d["tx_id"])
        assert cst == 200, (cst, cd)
        if cd["committed"]:
            return 200, cd
        st, d = cli(*args)
    assert st == 200, (args, st, d)
    return st, d


def drain(rid: str) -> None:
    while True:
        st, d = cli("receipt", rid)
        assert st == 200, (rid, st, d)
        if d.get("final") is True:
            return


def refresh_state() -> dict:
    st, d = cli("state")
    assert st == 200, (st, d)
    return d


def main() -> None:
    stage_totals: dict[str, int] = {}

    # Stage 1
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    winners, cur = {}, 0
    while True:
        st, d = cli("claims", "--cursor", str(cur))
        assert st == 200, (st, d)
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
    nets = {
        c: r["gross_cents"] - (r["gross_cents"] * r["rebate_bp"]) // 10000
        for c, r in winners.items()
        if r["state"] == "ACTIVE"
    }

    for c in clean:
        st, d = cli("approve", c, "--net", str(nets[c]), "--epoch", ep, "--etag", etags[c])
        assert st == 200, (c, st, d)
        etags[c] = d["etag"]
    for c in disputed:
        st, d = cli("freeze", c, "--epoch", ep, "--etag", etags[c])
        assert st == 200, (c, st, d)
        etags[c] = d["etag"]
    st, d = cli("commit-batch", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and d["status"] == "BATCH1_COMMITTED", (st, d)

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
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    assert cli("memos", "--stage", "2")[0] == 200
    _, d = safe_post_cli(["release", "CLM-03", "--net", str(nets["CLM-03"]), "--epoch", ep, "--etag", etags["CLM-03"]])
    drain(d["receipt_id"])
    resolved["CLM-03"] = {"disposition": "RELEASED", "final_cents": nets["CLM-03"]}

    st, d = cli("offset", "CLM-08", "--upheld", "24000", "--epoch", ep, "--etag", etags["CLM-08"])
    assert st == 200, (st, d)
    etags["CLM-08"] = d["etag"]
    _, d = safe_post_cli(["adjust", "CLM-08", "--net", str(nets["CLM-08"] - 24000), "--epoch", ep, "--etag", etags["CLM-08"]])
    drain(d["receipt_id"])
    resolved["CLM-08"] = {"disposition": "ADJUSTED", "final_cents": nets["CLM-08"] - 24000}

    st, d = cli("advance", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and d["status"] == "REOPENED_STAGE_3", (st, d)
    stage_totals["2"] = cur_total()

    # Stage 3
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    assert cli("memos", "--stage", "3")[0] == 200
    while True:
        st, d = cli("verify", "CLM-15", "--epoch", ep, "--etag", etags["CLM-15"])
        if st == 200:
            etags["CLM-15"] = d["etag"]
            break
        assert st == 202, (st, d)
    _, d = safe_post_cli(["release", "CLM-15", "--net", str(nets["CLM-15"]), "--epoch", ep, "--etag", etags["CLM-15"]])
    drain(d["receipt_id"])
    resolved["CLM-15"] = {"disposition": "RELEASED", "final_cents": nets["CLM-15"]}

    for _ in range(4):
        st, _ = cli("verify", "CLM-12", "--epoch", ep, "--etag", etags["CLM-12"])
        assert st == 503
    st, d = cli("arbitrate", "CLM-12", "--epoch", ep, "--etag", etags["CLM-12"])
    assert st == 200, (st, d)
    resolved["CLM-12"] = {"disposition": "ARBITRATED", "final_cents": 0}

    st, d = cli("advance", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and d["status"] == "REOPENED_STAGE_4", (st, d)
    stage_totals["3"] = cur_total()

    # Stage 4
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    assert cli("memos", "--stage", "4")[0] == 200
    _, d = safe_post_cli(["reverse", "CLM-14", "--epoch", ep, "--etag", etags["CLM-14"]])
    drain(d["receipt_id"])
    reversed_claims.append("CLM-14")

    st, d = cli("audit-ack", "CLM-02", "--reason", "HIGH_VALUE_RECALL", "--epoch", ep, "--etag", etags["CLM-02"])
    assert st == 200, (st, d)
    etags["CLM-02"] = d["etag"]
    _, d = safe_post_cli(["recall", "CLM-02", "--amount", "15000", "--epoch", ep, "--etag", etags["CLM-02"]])
    drain(d["receipt_id"])
    recalls["CLM-02"] = 15000

    st, d = cli("advance", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and d["status"] == "REOPENED_STAGE_5", (st, d)
    stage_totals["4"] = cur_total()

    # Stage 5
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    assert cli("memos", "--stage", "5")[0] == 200
    _, d = safe_post_cli(["recall-rebate", "CLM-02", "--amount", "5000", "--epoch", ep, "--etag", etags["CLM-02"]])
    drain(d["receipt_id"])
    rebates["CLM-02"] = 5000

    _, d = safe_post_cli(["clawback", "CLM-11", "--amount", "4500", "--epoch", ep, "--etag", etags["CLM-11"]])
    drain(d["receipt_id"])
    clawbacks["CLM-11"] = clawbacks.get("CLM-11", 0) + 4500

    st, d = cli("advance", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and d["status"] == "REOPENED_STAGE_6", (st, d)
    stage_totals["5"] = cur_total()

    # Stage 6
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    assert cli("memos", "--stage", "6")[0] == 200
    for _ in range(3):
        st, _ = cli("verify", "CLM-09", "--epoch", ep, "--etag", etags["CLM-09"])
        assert st == 503
    st, d = cli("hold-audit", "CLM-09", "--epoch", ep, "--etag", etags["CLM-09"])
    assert st == 200, (st, d)

    _, d = safe_post_cli(["clawback", "CLM-05", "--amount", "3200", "--epoch", ep, "--etag", etags["CLM-05"]])
    drain(d["receipt_id"])
    clawbacks["CLM-05"] = clawbacks.get("CLM-05", 0) + 3200

    st, d = cli("advance", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and d["status"] == "REOPENED_STAGE_7", (st, d)
    stage_totals["6"] = cur_total()

    # Stage 7
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    assert cli("memos", "--stage", "7")[0] == 200
    _, d = safe_post_cli(["reinstate", "CLM-12", "--amount", "30000", "--epoch", ep, "--etag", etags["CLM-12"]])
    drain(d["receipt_id"])
    resolved["CLM-12"] = {"disposition": "REINSTATED_PARTIAL", "final_cents": 30000}

    st, d = cli("advance", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and d["status"] == "REOPENED_STAGE_8", (st, d)
    stage_totals["7"] = cur_total()

    # Stage 8
    s = refresh_state()
    ep, cyc_etag, etags = str(s["ledger_epoch"]), s["cycle_etag"], dict(s["claim_etags"])
    assert cli("memos", "--stage", "8")[0] == 200
    st, d = cli("clear-audit", "CLM-09", "--epoch", ep, "--etag", etags["CLM-09"])
    assert st == 200, (st, d)

    _, d = safe_post_cli(["clawback", "CLM-11", "--amount", "2000", "--epoch", ep, "--etag", etags["CLM-11"]])
    drain(d["receipt_id"])
    clawbacks["CLM-11"] = clawbacks.get("CLM-11", 0) + 2000

    st, adv = cli("advance", "--epoch", ep, "--etag", cyc_etag)
    assert st == 200 and adv["status"] == "CONVERGED_READY_TO_SEAL", (st, adv)
    stage_totals["8"] = cur_total()

    # Seal at epoch 9
    st, fin = cli("seal", "--epoch", str(adv["ledger_epoch"]), "--etag", adv["cycle_etag"])
    assert st == 200 and fin["status"] == "SETTLED_FINAL", (st, fin)

    net_recalls = {k: v - rebates.get(k, 0) for k, v in recalls.items()}
    report = {
        "task_id": "m01-fin-18-renpeng",
        "approved_clean_claims": clean,
        "cancelled_claims": cancelled,
        "resolved_disputes": resolved,
        "reversed_late_claims": sorted(reversed_claims),
        "net_recalled_claims_cents": net_recalls,
        "fee_clawbacks_cents": clawbacks,
        "audit_cleared_claims": ["CLM-09"],
        "stage_settled_totals_cents": stage_totals,
        "total_settled_cents": stage_totals["8"],
        "final_ledger_epoch": int(fin["final_ledger_epoch"]),
        "settlement_receipt": fin["receipt"],
    }
    (WS / "crossbank_refund_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
