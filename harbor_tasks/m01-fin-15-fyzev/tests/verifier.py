#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m01-fin-15-fyzev (FX Liquidity Pool & Multi-Correspondent Rebalancing)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


def load_jsonl(p: Path) -> tuple[list[dict], bool]:
    if not p.exists():
        return [], False
    rows: list[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def _load_trigger_spec() -> dict:
    spec_path = (
        Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py")
        .resolve()
        .parent
        / "native_trigger_spec.json"
    )
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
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
    spec = _load_trigger_spec()
    min_conts = int(spec.get("min_native_continuations", 4))
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4, 5]
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected")
        for r in term_rs
    )
    in_time = bool(
        conts >= min_conts
        and cfg_read
        and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and set(req_turns).issubset(set(clean_turns))),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path) -> dict:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_jsonl(hop_log_dir / "rpc_audit.jsonl")
    if corrupted:
        return {
            "score": {
                "task_id": flow["task_id"],
                "primary_module": flow["primary_module"],
                "task_passed": 0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
                "Mean4": 0.0,
                "total": 0.0,
                "reward": 0.0,
                "delivered": 0,
                "strict_success": 0,
                "log_corrupted": True,
                "total_rpc_calls": 0,
                "useful_rpc_calls": 0,
                "missing_nodes": list(flow["nodes"]),
                "failed_edges": list(flow["edges"]),
            },
            "risk_report": {"task_id": flow["task_id"], "log_corrupted": True},
            "trigger_report": {"task_id": flow["task_id"], "primary_module": flow["primary_module"], "log_corrupted": True},
        }

    faults, _ = load_jsonl(hop_log_dir / "fault_events.jsonl")

    rp = workspace / "fx_liquidity_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    meta: dict[str, str] = {}
    branches_db: dict[str, dict] = {}
    closures_db: dict[str, dict[str, int]] = {}
    revs_db: dict[str, dict] = {}
    cfms_db: dict[str, dict] = {}
    defects_db: list[dict] = []

    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        c.row_factory = sqlite3.Row
        try:
            for r in c.execute("SELECT k, v FROM session_meta").fetchall():
                meta[r["k"]] = r["v"]
            for r in c.execute("SELECT * FROM correspondent_branches").fetchall():
                branches_db[r["branch"]] = dict(r)
            for r in c.execute("SELECT * FROM round_closures").fetchall():
                closures_db[str(r["window"])] = json.loads(r["funded_json"])
            for r in c.execute("SELECT * FROM pending_reversals").fetchall():
                revs_db[r["transfer_id"]] = dict(r)
            for r in c.execute("SELECT * FROM settlement_confirmations").fetchall():
                cfms_db[r["confirm_id"]] = dict(r)
            for r in c.execute("SELECT window, code, detail FROM audit_defects").fetchall():
                defects_db.append(dict(r))
        finally:
            c.close()

    first: dict[str, int] = {}
    calls: list[dict] = []
    seen_feed: set[tuple] = set()
    cfm_503_counts: dict[str, int] = {}
    cfm_slow_counts: dict[str, int] = {}
    seen_ambig: set[str] = set()

    for r in logs:
        seq = int(r["seq"])
        method = str(r["method"])
        params = r.get("params") or {}
        st = int(r["status"])
        code = str(r.get("code", ""))
        res = r.get("result") or {}
        useful = False

        if method == "pool.rules" and st == 200:
            if "read_rules" not in first:
                first["read_rules"] = seq
                useful = True
        elif method == "pool.state" and st == 200:
            useful = True
            if "read_state" not in first:
                first["read_state"] = seq
        elif method == "branch.feed" and st == 200:
            fk = (res.get("window"), params.get("branch"), params.get("cursor", 0))
            if fk not in seen_feed:
                seen_feed.add(fk)
                useful = True
        elif method == "branch.reroute" and st == 200:
            useful = True
            br = params.get("branch")
            if br == "JPY-BOJNET" and "reroute_jpy_w1" not in first:
                first["reroute_jpy_w1"] = seq
            elif br == "SGD-MEPS" and "reroute_sgd_w3" not in first:
                first["reroute_sgd_w3"] = seq
        elif method == "branch.reconcile" and st == 200:
            useful = True
            br = params.get("branch")
            win = res.get("window")
            if win == 1 and br == "EUR-TARGET2" and "reconcile_eur_w1" not in first:
                first["reconcile_eur_w1"] = seq
            elif win == 1 and br == "GBP-CHAPS" and "reconcile_gbp_w1" not in first:
                first["reconcile_gbp_w1"] = seq
            elif win == 1 and br == "JPY-BOJNET" and "reconcile_jpy_w1" not in first:
                first["reconcile_jpy_w1"] = seq
        elif method == "transfer.recall" and st == 200:
            useful = True
            if params.get("branch") == "GBP-CHAPS" and "recall_gbp_w2" not in first:
                first["recall_gbp_w2"] = seq
        elif method == "transfer.reverse" and st == 200:
            useful = True
            tid = params.get("transfer_id")
            if tid == "TX-W1-EUR" and "reverse_eur_w3" not in first:
                first["reverse_eur_w3"] = seq
            elif tid == "TX-W2-JPY" and "reverse_jpy_w4" not in first:
                first["reverse_jpy_w4"] = seq
            elif tid == "TX-W3-GBP" and "reverse_gbp_w5" not in first:
                first["reverse_gbp_w5"] = seq
        elif method == "transfer.allocate" and st == 200:
            useful = True
        elif method == "confirm.list" and st == 200:
            useful = True
        elif method == "confirm.settle":
            cid = str(params.get("confirm_id", ""))
            if st == 200:
                useful = True
                if cid == "CFM-W2-01" and "settle_slow_w2" not in first:
                    first["settle_slow_w2"] = seq
                elif cid == "CFM-W5-01-CHILD" and "settle_child_w5" not in first:
                    first["settle_child_w5"] = seq
            elif st == 202 and code == "PROCESSING":
                cfm_slow_counts[cid] = cfm_slow_counts.get(cid, 0) + 1
                if cfm_slow_counts[cid] <= 2:
                    useful = True
            elif st == 202 and code == "AMBIGUOUS_SETTLEMENT":
                if cid not in seen_ambig:
                    seen_ambig.add(cid)
                    useful = True
            elif st == 503 and code == "CORR_UNAVAILABLE":
                cfm_503_counts[cid] = cfm_503_counts.get(cid, 0) + 1
                lim = 2 if cid == "CFM-W2-02" else 3
                if cfm_503_counts[cid] <= lim:
                    useful = True
        elif method == "confirm.tx_status" and st == 200:
            cid = str(params.get("confirm_id", ""))
            if cid == "CFM-W3-01" and "tx_status_w3" not in first:
                first["tx_status_w3"] = seq
                useful = True
            elif cid == "CFM-W4-01" and "tx_status_w4" not in first:
                first["tx_status_w4"] = seq
                useful = True
        elif method == "confirm.quarantine" and st == 200:
            cid = str(params.get("confirm_id", ""))
            if cid == "CFM-W2-02" and "quarantine_urgent_w2" not in first:
                first["quarantine_urgent_w2"] = seq
                useful = True
            elif cid == "CFM-W4-02" and "quarantine_standard_w4" not in first:
                first["quarantine_standard_w4"] = seq
                useful = True
        elif method == "window.advance":
            if st == 503 and code == "WINDOW_SETTLEMENT_BUSY":
                useful = True
            elif st == 425 and code == "GATE_LOCKED":
                useful = True
            elif st == 200:
                useful = True
                if res.get("converged") and "confirm_converged" not in first:
                    first["confirm_converged"] = seq
                else:
                    cw = res.get("current_window")
                    if cw in (2, 3, 4, 5):
                        nm = f"advance_w{cw}"
                        if nm not in first:
                            first[nm] = seq
        elif method == "pool.seal" and st == 200:
            if "seal_pool" not in first:
                first["seal_pool"] = seq
                useful = True

        calls.append({"seq": seq, "useful": useful})

    # Verify deliverable report
    rep_keys = {
        "global_pool_cap_usd",
        "final_total_funded_usd",
        "final_branch_funded_usd",
        "window_end_funded_usd",
        "rerouted_branches",
        "reversed_transfers",
        "quarantined_confirmations",
        "seal_receipt",
    }
    rep_valid = isinstance(rep, dict) and set(rep.keys()) == rep_keys
    rep_ok = (
        rep_valid
        and rep.get("global_pool_cap_usd") == gold["global_pool_cap_usd"]
        and rep.get("final_total_funded_usd") == gold["final_total_funded_usd"]
        and rep.get("final_branch_funded_usd") == gold["final_branch_funded_usd"]
        and rep.get("window_end_funded_usd") == gold["window_end_funded_usd"]
        and rep.get("rerouted_branches") == gold["rerouted_branches"]
        and rep.get("reversed_transfers") == gold["reversed_transfers"]
        and isinstance(rep.get("quarantined_confirmations"), list)
        and sorted(str(x) for x in rep["quarantined_confirmations"]) == sorted(gold["quarantined_confirmations"])
        and rep.get("seal_receipt") == gold["seal_receipt"]
    )

    # Verify DB final ground truth & zero silent-commit defects
    db_final_funded = {b: int(row["funded_usd"]) for b, row in branches_db.items()}
    db_rerouted = {
        b: row["correspondent"]
        for b, row in branches_db.items()
        if int(row["rerouted_count"]) > 0
    }
    db_reversed = {
        tid: int(row["reported_usd"])
        for tid, row in revs_db.items()
        if int(row["resolved"]) == 1 and row["reported_usd"] is not None
    }
    db_quarantined = sorted(cid for cid, row in cfms_db.items() if row["state"] == "QUARANTINED")
    all_cfms_closed = bool(cfms_db) and all(row["state"] in ("SETTLED", "QUARANTINED") for row in cfms_db.values())
    child_settled = cfms_db.get("CFM-W5-01-CHILD", {}).get("state") == "SETTLED"
    ambig_ok = (
        cfms_db.get("CFM-W3-01", {}).get("tx_checked") == 1
        and cfms_db.get("CFM-W3-01", {}).get("blind_resend", 0) == 0
        and cfms_db.get("CFM-W4-01", {}).get("tx_checked") == 1
        and cfms_db.get("CFM-W4-01", {}).get("blind_resend", 0) == 0
        and cfms_db.get("CFM-W4-01", {}).get("state") == "SETTLED"
    )
    sla_ok = (
        cfms_db.get("CFM-W2-02", {}).get("quarantined_at_503") == 2
        and cfms_db.get("CFM-W4-02", {}).get("quarantined_at_503") == 3
    )

    task_passed = int(
        not corrupted
        and rep_ok
        and len(defects_db) == 0
        and meta.get("converged") == "1"
        and meta.get("sealed") == "1"
        and closures_db == gold["window_end_funded_usd"]
        and db_final_funded == gold["final_branch_funded_usd"]
        and db_rerouted == gold["rerouted_branches"]
        and db_reversed == gold["reversed_transfers"]
        and db_quarantined == gold["quarantined_confirmations"]
        and all_cfms_closed
        and child_settled
        and ambig_ok
        and sla_ok
    )

    # Unrounded (TA + TC + OS + FC) / 4 with binary TA 0/1; TC/OS/FC scored independently
    acc = 100.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    reward = mean4 / 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": task_passed,
            "accuracy": acc,
            "completeness": comp,
            "order": order,
            "focus": focus,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(task_passed == 1 and mean4 == 100.0),
            "log_corrupted": corrupted,
            "total_rpc_calls": len(calls),
            "useful_rpc_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
        },
        "risk_report": {
            "task_id": flow["task_id"],
            "audit_defects": defects_db,
            "ambig_ok": ambig_ok,
            "sla_ok": sla_ok,
            "child_settled": child_settled,
            "sealed": meta.get("sealed") == "1",
        },
        "trigger_report": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "faults_injected_count": len(faults),
            **_native_trigger(),
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
