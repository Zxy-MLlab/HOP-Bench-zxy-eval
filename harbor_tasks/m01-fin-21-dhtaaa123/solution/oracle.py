#!/usr/bin/env python3
"""Reference oracle for m01-fin-21-dhtaaa123 using the official `yc-reg` CLI."""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any

WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
CLI_BIN = os.environ.get("YC_CLI", shutil.which("yc-reg") or "/usr/local/bin/yc-reg")
DEALERS = ("PD-ALPHA", "PD-BETA", "PD-GAMMA", "PD-DELTA", "PD-EPSILON")
TENORS = ("3M", "1Y", "2Y", "5Y", "10Y", "30Y")
SLA_503_COUNTS = {"TIER1": 4, "TIER2": 3, "TIER3": 2}


def run_cli(*args: str) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, "-IB", CLI_BIN, *args] if CLI_BIN.endswith(".py") or not os.access(CLI_BIN, os.X_OK) else [CLI_BIN, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=os.environ.copy())
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    err = json.loads(proc.stderr)
    return int(err.get("http_status", 0)), err.get("body", err)


def compute_curve(books: dict[tuple[str, str], int], threshold_bp: int) -> tuple[dict[str, int], dict[str, int], list[str]]:
    medians = {
        tenor: int(statistics.median(sorted(books[(d, tenor)] for d in DEALERS)))
        for tenor in TENORS
    }
    spreads = {
        "2Y-10Y": medians["10Y"] - medians["2Y"],
        "2Y-30Y": medians["30Y"] - medians["2Y"],
        "3M-10Y": medians["10Y"] - medians["3M"],
    }
    alerts = sorted(name for name, val in spreads.items() if val < threshold_bp)
    return medians, spreads, alerts


def process_flagged(
    items: list[dict[str, Any]],
    books: dict[tuple[str, str], int],
    quarantined: list[str],
    confirmed_slow: list[str],
) -> None:
    for item in items:
        mode = item["mode"]
        qid = item["quote_id"]
        if mode == "POISON_FEED":
            need = SLA_503_COUNTS[item["sla_tier"]]
            for _ in range(need):
                st, _ = run_cli("revalidate", qid)
                assert st == 503, f"expected 503 for {qid}, got {st}"
            st, resp = run_cli("quarantine", qid)
            assert st == 200 and resp.get("status") == "QUARANTINED", (st, resp)
            quarantined.append(qid)
        elif mode == "SLOW_ACK":
            while True:
                st, resp = run_cli("revalidate", qid)
                if st == 200 and resp.get("status") == "CONFIRMED":
                    books[(item["dealer"], item["tenor"])] = int(resp["yield_bp"])
                    confirmed_slow.append(qid)
                    break
                assert st == 202, f"expected 202 for {qid}, got {st}: {resp}"


def commit_stage(stage_no: int, medians: dict[str, int], alerts: list[str], threshold_bp: int) -> dict[str, Any]:
    payload = json.dumps(
        {"medians_bp": medians, "alert_spreads": alerts, "threshold_bp": threshold_bp},
        sort_keys=True,
    )
    st, resp = run_cli("commit", "--stage", str(stage_no), "--payload", payload)
    if st == 202 and resp.get("status") == "AMBIGUOUS_COMMIT":
        tx_st, tx = run_cli("tx-status", "--stage", str(stage_no))
        assert tx_st == 200, (tx_st, tx)
        if not tx.get("committed"):
            st2, resp2 = run_cli("commit", "--stage", str(stage_no), "--payload", payload)
            assert st2 == 200, (st2, resp2)
            return resp2
        return tx
    assert st == 200, (st, resp)
    return resp


def main() -> None:
    books: dict[tuple[str, str], int] = {}
    seqs: dict[tuple[str, str], int] = {}
    history_books: dict[int, dict[tuple[str, str], int]] = {}
    alert_history: dict[str, list[str]] = {}
    threshold_history: dict[str, int] = {}
    quarantined: list[str] = []
    confirmed_slow: list[str] = []
    active_threshold = 0

    # Stage 1: drain opening pages
    page = 0
    while True:
        st, data = run_cli("opening", "--page", str(page))
        assert st == 200, (st, data)
        for q in data["quotes"]:
            if q["stale"]:
                continue
            key = (q["dealer"], q["tenor"])
            if key not in seqs or q["seq"] > seqs[key]:
                seqs[key] = q["seq"]
                books[key] = int(q["yield_bp"])
        if not data["has_more"]:
            break
        page = int(data["next_page"])

    history_books[1] = dict(books)
    m1, _, a1 = compute_curve(books, active_threshold)
    alert_history["1"] = a1
    threshold_history["1"] = active_threshold
    commit_stage(1, m1, a1, active_threshold)

    # Stages 2..6
    final_medians: dict[str, int] = {}
    final_spreads: dict[str, int] = {}
    final_alerts: list[str] = []
    for stage_no in range(2, 7):
        st, feed = run_cli("feed", "--stage", str(stage_no))
        assert st == 200, (stage_no, st, feed)
        policy = feed.get("policy_update")
        if isinstance(policy, dict) and "inversion_threshold_bp" in policy:
            active_threshold = int(policy["inversion_threshold_bp"])
        for rev in feed.get("revisions", []):
            books[(rev["dealer"], rev["tenor"])] = int(rev["yield_bp"])
        for ret in feed.get("retractions", []):
            if ret["action"] == "REVERT_TO_STAGE":
                target = int(ret["target_stage"])
                key = (ret["dealer"], ret["tenor"])
                books[key] = history_books[target][key]
        process_flagged(feed.get("flagged_quotes", []), books, quarantined, confirmed_slow)
        history_books[stage_no] = dict(books)
        meds, spreads, alerts = compute_curve(books, active_threshold)
        alert_history[str(stage_no)] = alerts
        threshold_history[str(stage_no)] = active_threshold
        commit_stage(stage_no, meds, alerts, active_threshold)
        if stage_no == 6:
            final_medians, final_spreads, final_alerts = meds, spreads, alerts

    # Finality close-check polling
    while True:
        st, chk = run_cli("close-check")
        if st == 200 and chk.get("close_ready") is True:
            break
        assert st == 202, (st, chk)

    # Final immutable seal
    seal_payload = json.dumps(
        {"medians_bp": final_medians, "alert_spreads": final_alerts, "threshold_bp": active_threshold},
        sort_keys=True,
    )
    st, seal_resp = run_cli("seal", "--payload", seal_payload)
    assert st == 200 and seal_resp.get("status") == "SEALED", (st, seal_resp)

    report = {
        "task_id": "m01-fin-21-dhtaaa123",
        "quarantined_quotes": sorted(quarantined),
        "confirmed_slow_quotes": sorted(confirmed_slow),
        "applied_threshold_by_stage": threshold_history,
        "stage_alert_history": alert_history,
        "final_medians_bp": final_medians,
        "final_spreads_bp": final_spreads,
        "final_alert_spreads": final_alerts,
        "audit_commit_count": int(seal_resp["audit_commit_count"]),
        "register_seal": seal_resp["register_seal"],
    }
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "yield_curve_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
