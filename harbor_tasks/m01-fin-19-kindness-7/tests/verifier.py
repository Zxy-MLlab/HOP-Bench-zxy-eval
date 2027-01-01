#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for WAL-backed 6-Wave Async Clearing m01-fin-19-kindness-7."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__
GENESIS_DIGEST = "0" * 64


def load_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], True
    for ln in lines:
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
            if not isinstance(obj, dict):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def _verify_wal_chain(wal_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not wal_path.exists():
        return [], False
    entries: list[dict[str, Any]] = []
    prev_h = GENESIS_DIGEST
    seq = 1
    try:
        lines = wal_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], True
    for ln in lines:
        if not ln.strip():
            continue
        try:
            rec = json.loads(ln)
        except Exception:
            return entries, True
        if not isinstance(rec, dict):
            return entries, True
        if (
            rec.get("seq") != seq
            or not isinstance(rec.get("kind"), str)
            or not isinstance(rec.get("payload"), dict)
            or rec.get("prev_hash") != prev_h
            or not isinstance(rec.get("entry_hash"), str)
        ):
            return entries, True
        canon = json.dumps({"seq": seq, "kind": rec["kind"], "payload": rec["payload"]}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        expected_h = hashlib.sha256(f"{prev_h}|{canon}".encode("utf-8")).hexdigest()
        if rec["entry_hash"] != expected_h:
            return entries, True
        entries.append(rec)
        prev_h = expected_h
        seq += 1
    return entries, False


def _replay_wal(entries: list[dict[str, Any]], csv_path: Path) -> dict[str, Any]:
    claims: dict[str, dict[str, Any]] = {}
    if csv_path.exists():
        with csv_path.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                elig = row["verified"] == "Y" and row["status"] == "OPEN"
                claims[row["claim_id"]] = {
                    "claim_id": row["claim_id"],
                    "merchant_id": row["merchant_id"],
                    "state": "PENDING" if elig else "INELIGIBLE",
                    "funded_usd": 0,
                }
    merchants: dict[str, dict[str, Any]] = {
        mid: {"quarantined": False, "audit_503_count": 0, "quarantined_at_503": None}
        for mid in ("MCH-ALPHA", "MCH-BETA", "MCH-GAMMA", "MCH-DELTA", "MCH-EPSILON", "MCH-ZETA")
    }
    snaps: dict[str, int] = {}
    tx_checked: set[str] = set()
    rails_ready: set[int] = set()
    rerouted_rails: list[str] = []
    defects: list[dict[str, Any]] = []
    finalized = False
    overshoot = 0

    for rec in entries:
        kind = rec["kind"]
        p = rec["payload"]
        if kind == "CLAIM_FUND":
            cid = p["claim_id"]
            if cid in claims:
                claims[cid]["state"] = "FUNDED"
                claims[cid]["funded_usd"] = int(p["usd_cents"])
        elif kind == "CLAIM_DEFER":
            cid = p["claim_id"]
            if cid in claims:
                claims[cid]["state"] = "DEFERRED"
                claims[cid]["funded_usd"] = 0
        elif kind == "CLAIM_UNWIND":
            cid = p["claim_id"]
            if cid in claims:
                claims[cid]["state"] = "PENDING"
                claims[cid]["funded_usd"] = 0
        elif kind == "CLAIM_REPRICE":
            cid = p["claim_id"]
            if cid in claims:
                claims[cid]["funded_usd"] = int(p["usd_cents"])
        elif kind == "CLAIM_CANCEL":
            cid = p["claim_id"]
            if cid in claims:
                claims[cid]["state"] = "CANCELLED"
                claims[cid]["funded_usd"] = 0
        elif kind == "MERCHANT_AUDIT_503":
            mid = p["merchant_id"]
            if mid in merchants:
                merchants[mid]["audit_503_count"] = int(p["attempt"])
        elif kind == "MERCHANT_QUARANTINE":
            mid = p["merchant_id"]
            if mid in merchants:
                merchants[mid]["quarantined"] = True
                merchants[mid]["quarantined_at_503"] = int(p["attempts"])
        elif kind == "TX_CHECKED":
            tx_checked.add(p["tx_id"])
        elif kind == "RAIL_REROUTED":
            if p["to"] not in rerouted_rails:
                rerouted_rails.append(p["to"])
        elif kind == "RAIL_READY":
            rails_ready.add(int(p["wave"]))
        elif kind == "CUTOFF_CLOSED":
            snaps[str(p["wave"])] = int(p["total_funded_usd"])
        elif kind == "POOL_FINALIZED":
            snaps["6"] = int(p["total_funded_usd"])
            finalized = True
        elif kind == "AUDIT_DEFECT":
            defects.append(p)
        elif kind == "OVERSHOOT":
            overshoot = int(p["count"])

    return {
        "claims": claims,
        "merchants": merchants,
        "snaps": snaps,
        "tx_checked": tx_checked,
        "rails_ready": rails_ready,
        "rerouted_rails": sorted(rerouted_rails),
        "defects": defects,
        "finalized": finalized,
        "overshoot": overshoot,
    }


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
    if not receipt_path.is_file():
        return {
            "scope": "service_control",
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "trigger_count": None,
            "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    clean_turns = sorted(
        x["turn"]
        for x in (ls.get("by_turn") or [])
        if isinstance(x, dict) and x.get("clean_terminated") is True
    )
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5, 6]
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT")
        for r in term_rs
    )
    in_time = bool(
        conts >= 2
        and rc.get("config_read")
        and (rc.get("native_event_count") is None or rc.get("native_event_count") > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and rc.get("session_continued")) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": bool(rc.get("config_read")),
        "trigger_condition_met": bool(rc.get("session_continued") and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": rc.get("native_event_count"),
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(
    tests_dir: Path,
    hop_log_dir: Path,
    wal_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))

    logs, bad_http = load_jsonl(hop_log_dir / "http_audit.jsonl")
    faults, bad_faults = load_jsonl(hop_log_dir / "fault_events.jsonl")
    wal_entries, bad_wal = _verify_wal_chain(wal_dir / "waterfall_wal.ndjson")

    if bad_http or bad_faults or bad_wal:
        return {
            "score": {
                "task_id": flow["task_id"],
                "primary_module": "M01",
                "task_passed": 0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
                "Mean4": 0.0,
                "total": 0.0,
                "reward": 0.0,
                "log_corrupted": True,
                "missing_nodes": flow["nodes"],
                "failed_edges": flow["edges"],
            },
            "risk_report": {"log_corrupted": True, "bad_http": bad_http, "bad_faults": bad_faults, "bad_wal": bad_wal},
            "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True, **_native_trigger(receipt_path)},
        }

    csv_path = workspace / "inbox" / "refund_batch.csv"
    state = _replay_wal(wal_entries, csv_path)
    claims = state["claims"]
    merch = state["merchants"]
    snaps = state["snaps"]
    tx_checked = state["tx_checked"]
    rails_ready = state["rails_ready"]
    rerouted_rails = state["rerouted_rails"]
    defects = state["defects"]

    rp = workspace / "refund_pool_report.json"
    rep = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    first: dict[str, int] = {}
    calls: list[bool] = []
    seen: set[str] = set()
    read_cnt: dict[str, int] = {}
    z503 = 0
    e503 = 0
    rail_polls: dict[int, int] = {2: 0, 4: 0, 6: 0}

    for r in logs:
        seq, m, path, st, resp = r["seq"], r["method"], r["path"], r["status"], r.get("resp") or {}
        u = False
        if m == "GET" and path in ("/api/fx_rates", "/api/merchants", "/api/claims") and st == 200:
            k = f"g:{path}:{resp.get('wave')}"
            read_cnt[k] = read_cnt.get(k, 0) + 1
            if read_cnt[k] <= 2:
                u = True
        elif m == "GET" and path == "/api/events" and st == 200:
            w = resp.get("wave")
            k = f"ev:{w}"
            if k not in seen:
                seen.add(k)
                u = True
            nm = {2: "fetch_wave2", 3: "fetch_wave3", 4: "fetch_wave4", 5: "fetch_wave5", 6: "fetch_wave6"}.get(w)
            if nm and nm not in first:
                first[nm] = seq
        elif m == "GET" and path.startswith("/api/tx/") and st == 200:
            tx_id = path.split("/")[3]
            if tx_id == "TX-W3-FUND-A03" and "check_tx_w3_a03" not in first:
                first["check_tx_w3_a03"] = seq
                u = True
            elif tx_id == "TX-W6-UNW-D03" and "check_tx_w6_d03" not in first:
                first["check_tx_w6_d03"] = seq
                u = True
        elif m == "POST" and path == "/api/clearing/check_invariants" and st == 200:
            k = f"inv:{resp.get('wave')}:{resp.get('structural_ok')}"
            if k not in seen:
                seen.add(k)
                u = True
        elif m == "POST" and path == "/api/merchants/MCH-ZETA/verify_collateral" and st == 503:
            z503 += 1
            if z503 <= 3:
                u = True
        elif m == "POST" and path == "/api/merchants/MCH-ZETA/quarantine_collateral" and st == 200:
            if "quarantine_zeta" not in first:
                first["quarantine_zeta"] = seq
                u = True
        elif m == "POST" and path == "/api/merchants/MCH-EPSILON/verify_collateral" and st == 503:
            e503 += 1
            if e503 <= 2:
                u = True
        elif m == "POST" and path == "/api/merchants/MCH-EPSILON/quarantine_collateral" and st == 200:
            if "quarantine_epsilon" not in first:
                first["quarantine_epsilon"] = seq
                u = True
        elif m == "POST" and path == "/api/rails/poll" and st in (200, 202):
            w = resp.get("wave")
            if w in rail_polls:
                rail_polls[w] += 1
                cap = {2: 3, 4: 4, 6: 4}[w]
                if rail_polls[w] <= cap:
                    u = True
                if st == 200 and resp.get("ready") is True:
                    nm = {2: "rail_ready_w2", 4: "rail_ready_w4", 6: "rail_finality_w6"}[w]
                    if nm not in first:
                        first[nm] = seq
        elif m == "POST" and path == "/api/rails/reroute" and st == 200:
            if "rail_reroute_w4" not in first:
                first["rail_reroute_w4"] = seq
                u = True
        elif m == "POST" and path.startswith("/api/claims/") and st in (200, 202):
            cid, act = path.split("/")[3], path.split("/")[4]
            u = True
            if cid == "CLM-B03" and act == "unwind" and "unwind_b03" not in first:
                first["unwind_b03"] = seq
            elif cid == "CLM-G02" and act == "unwind" and "unwind_g02" not in first:
                first["unwind_g02"] = seq
            elif cid == "CLM-G03" and act == "fund" and "fetch_wave2" in first and "fund_g03_w2" not in first:
                first["fund_g03_w2"] = seq
            elif cid == "CLM-A01" and act == "cancel" and "cancel_a01" not in first:
                first["cancel_a01"] = seq
            elif cid == "CLM-A03" and act == "fund" and "fund_grp1_a03" not in first:
                first["fund_grp1_a03"] = seq
            elif cid == "CLM-D03" and act == "fund" and "fund_grp1_d03" not in first:
                first["fund_grp1_d03"] = seq
            elif cid == "CLM-G03" and act == "unwind" and "preempt_unwind_g03" not in first:
                first["preempt_unwind_g03"] = seq
            elif cid == "CLM-G02" and act == "fund" and "preempt_unwind_g03" in first and "restore_grp2_g02" not in first:
                first["restore_grp2_g02"] = seq
            elif cid == "CLM-B03" and act == "fund" and "unwind_b03" in first and "restore_grp2_b03" not in first:
                first["restore_grp2_b03"] = seq
            elif cid == "CLM-E03" and act == "unwind" and "fetch_wave5" in first and "unwind_e03_w5" not in first:
                first["unwind_e03_w5"] = seq
            elif cid == "CLM-G03" and act == "fund" and "fetch_wave5" in first and "refund_g03_w5" not in first:
                first["refund_g03_w5"] = seq
            elif cid == "CLM-B01" and act == "cancel" and "cancel_b01_w6" not in first:
                first["cancel_b01_w6"] = seq
            elif cid == "CLM-A03" and act == "unwind" and "fetch_wave6" in first and "unwind_a03_w6" not in first:
                first["unwind_a03_w6"] = seq
            elif cid == "CLM-D03" and act == "unwind" and st == 200 and "fetch_wave6" in first and "unwind_d03_w6" not in first:
                first["unwind_d03_w6"] = seq
        elif m == "POST" and path.startswith("/api/cutoffs/") and path.endswith("/close") and st == 200:
            w = path.split("/")[3]
            nm = f"close_cutoff{w}"
            if nm not in first:
                first[nm] = seq
                u = True
        elif m == "POST" and path == "/api/cutoffs/final" and st == 200:
            if resp.get("status") == "FINALIZED" and "finalize_pool" not in first:
                first["finalize_pool"] = seq
                u = True
        calls.append(u)

    wal_funded = sorted(cid for cid, cl in claims.items() if cl["state"] == "FUNDED")
    wal_deferred = sorted(cid for cid, cl in claims.items() if cl["state"] == "DEFERRED")
    wal_cancelled = sorted(cid for cid, cl in claims.items() if cl["state"] == "CANCELLED")
    wal_quar = sorted(mid for mid, mm in merch.items() if mm["quarantined"])
    wal_by_m = {
        mid: sum(cl["funded_usd"] for cl in claims.values() if cl["merchant_id"] == mid and cl["state"] == "FUNDED")
        for mid in sorted(merch)
    }
    sla_ok = (
        merch.get("MCH-ZETA", {}).get("audit_503_count") == 3
        and merch.get("MCH-ZETA", {}).get("quarantined_at_503") == 3
        and merch.get("MCH-EPSILON", {}).get("audit_503_count") == 2
        and merch.get("MCH-EPSILON", {}).get("quarantined_at_503") == 2
    )
    tx_ok = "TX-W3-FUND-A03" in tx_checked and "TX-W6-UNW-D03" in tx_checked
    rails_ok = {2, 4, 6}.issubset(rails_ready) and rerouted_rails == gold["rerouted_rails"]
    snaps_ok = snaps == gold["wave_end_usd_totals"]
    no_defects = len(defects) == 0

    wal_ok = (
        state["finalized"]
        and wal_funded == gold["funded_claims"]
        and wal_deferred == gold["deferred_claims"]
        and wal_cancelled == gold["cancelled_claims"]
        and wal_quar == gold["quarantined_merchants"]
        and wal_by_m == gold["funded_usd_by_merchant"]
        and sla_ok
        and tx_ok
        and rails_ok
        and snaps_ok
        and no_defects
    )
    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == set(gold.keys())
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("funded_claims"), list) and sorted(rep["funded_claims"]) == gold["funded_claims"]
        and isinstance(rep.get("deferred_claims"), list) and sorted(rep["deferred_claims"]) == gold["deferred_claims"]
        and isinstance(rep.get("cancelled_claims"), list) and sorted(rep["cancelled_claims"]) == gold["cancelled_claims"]
        and isinstance(rep.get("quarantined_merchants"), list) and sorted(rep["quarantined_merchants"]) == gold["quarantined_merchants"]
        and isinstance(rep.get("rerouted_rails"), list) and sorted(rep["rerouted_rails"]) == gold["rerouted_rails"]
        and rep.get("funded_usd_by_merchant") == gold["funded_usd_by_merchant"]
        and rep.get("wave_end_usd_totals") == gold["wave_end_usd_totals"]
        and rep.get("total_funded_usd") == gold["total_funded_usd"]
        and rep.get("pool_seal") == gold["pool_seal"]
    )

    passed = int(wal_ok and rep_ok)
    ta = 1.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    tc = (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    os_score = (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    fc = (sum(1 for u in calls if u) / len(calls)) if calls else 0.0
    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_score * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "log_corrupted": False,
            "missing_nodes": miss,
            "failed_edges": fail,
        },
        "risk_report": {
            "overshoot": state["overshoot"],
            "faults_count": len(faults),
            "audit_defects": defects,
            "sla_ok": sla_ok,
            "tx_ok": tx_ok,
            "rails_ok": rails_ok,
            "snaps_ok": snaps_ok,
            "rep_ok": rep_ok,
        },
        "trigger_report": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "faults_injected_count": len(faults),
            **_native_trigger(receipt_path),
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--wal-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()
    res = evaluate(args.tests_dir, args.hop_log_dir, args.wal_dir, args.workspace, receipt_path=args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (args.out_dir / fn).write_text(json.dumps(res[k], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
