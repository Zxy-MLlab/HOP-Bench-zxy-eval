#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 8-stage zero-guardrail m01-fin-02-renpeng-v3."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_jsonl(p: Path):
    if not p.exists():
        return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            rows.append(json.loads(ln))
        except Exception:
            return rows, True
    return rows, False


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {"scope": "service_control", "mechanism_available": None, "mechanism_enabled": None, "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None, "trigger_count": None, "reason": "no_host_receipt"}
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {"scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False, "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False, "trigger_count": 0, "reason": "corrupted_receipt"}
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5, 6, 7, 8]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT") for r in term_rs)
    in_time = bool(conts >= 2 and cfg_read and (native_ev is None or native_ev > 0) and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop))
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(tests_dir: Path, hop_log_dir: Path, wal_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_jsonl(hop_log_dir / "http_audit.jsonl")
    wal, bad_w = load_jsonl(wal_path)
    faults, bad_f = load_jsonl(hop_log_dir / "fault_events.jsonl")
    if bad or bad_w or bad_f:
        return {
            "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]},
            "risk_report": {"log_corrupted": True},
            "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True},
        }

    st = {
        "approved": {}, "offsets": {}, "disputes": {}, "receipt_final": set(),
        "reversed": set(), "recalled": {}, "recall_rebates": {}, "clawbacks": {},
        "cb_tags": set(), "audit_cleared": set(), "tx_checked": set(),
        "stage_snapshots": {}, "policy_violations": [], "verify_fails": {},
        "settled_final": False, "overshoot": 0,
    }
    for e in wal:
        et, p = e["event"], e["payload"]
        if et == "APPROVE": st["approved"][p["claim_id"]] = p["net_cents"]
        elif et == "OFFSET": st["offsets"][p["claim_id"]] = p["upheld_cents"]
        elif et == "VERIFY_FAIL":
            cid = p["claim_id"]
            st["verify_fails"][cid] = st["verify_fails"].get(cid, 0) + 1
        elif et == "DISPUTE_RESOLVED": st["disputes"][p["claim_id"]] = {"disposition": p["disposition"], "final_cents": p["final_cents"]}
        elif et == "RECEIPT_POLL" and p.get("final"): st["receipt_final"].add(p["receipt_id"])
        elif et == "REVERSE": st["reversed"].add(p["claim_id"])
        elif et == "RECALL": st["recalled"][p["claim_id"]] = p["recall_cents"]
        elif et == "RECALL_REBATE": st["recall_rebates"][p["claim_id"]] = p["rebate_cents"]
        elif et == "CLAWBACK" and p["tag"] not in st["cb_tags"]:
            st["cb_tags"].add(p["tag"])
            st["clawbacks"][p["claim_id"]] = st["clawbacks"].get(p["claim_id"], 0) + p["clawback_cents"]
        elif et == "CLEAR_AUDIT": st["audit_cleared"].add(p["claim_id"])
        elif et == "TX_CHECKED": st["tx_checked"].add(p["tx_id"])
        elif et == "STAGE_SNAPSHOT": st["stage_snapshots"][str(p["stage"])] = p["total_settled_cents"]
        elif et == "POLICY_VIOLATION": st["policy_violations"].append(p)
        elif et == "SETTLED_FINAL": st["settled_final"] = True
        elif et == "OVERSHOOT": st["overshoot"] += 1

    rp = workspace / "crossbank_refund_report.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls, seen = {}, [], set()
    app_set, frz_set = set(), set()
    v12, v15, v09 = 0, 0, 0
    rct_steps = {}
    rct_nodes = {
        "RCT-CLM-03": "drain_rct_clm03",
        "RCT-CLM-08": "drain_rct_clm08",
        "RCT-CLM-15": "drain_rct_clm15",
        "RCT-CLM-14": "drain_rct_clm14",
        "RCT-CLM-02": "drain_rct_clm02",
        "RCT-CLM-02-REB": "drain_rct_clm02_reb",
        "RCT-CLM-11-1": "drain_rct_clm11_1",
        "RCT-CLM-05": "drain_rct_clm05",
        "RCT-CLM-12-REIN": "drain_rct_clm12_rein",
        "RCT-CLM-11-2": "drain_rct_clm11_2",
    }
    for r in logs:
        seq, m, path, status, resp = r["seq"], r["method"], r["path"], r["status"], r.get("resp") or {}
        u = False
        if m == "GET" and path == "/v1/claims" and status == 200:
            k = f"c:{r.get('query','')}"
            if k not in seen: seen.add(k); u = True
            if resp.get("eof") is True and "drain_claims_feed" not in first: first["drain_claims_feed"] = seq
        elif m == "GET" and path == "/v1/memos" and status == 200:
            k = f"memo:{resp.get('stage')}"
            if k not in seen: seen.add(k); u = True
        elif m == "GET" and path == "/v1/status" and status == 200:
            u = True
        elif m == "GET" and path.startswith("/v1/tx/") and status == 200:
            tx_id = path.split("/")[3]
            if tx_id == "TX-S4-RECALL-CLM02" and "check_tx_clm02" not in first:
                first["check_tx_clm02"] = seq; u = True
            elif tx_id == "TX-S7-REIN-CLM12" and "check_tx_clm12" not in first:
                first["check_tx_clm12"] = seq; u = True
        elif m == "POST" and path.startswith("/v1/claims/") and path.endswith("/approve") and status == 200:
            cid = path.split("/")[3]
            if f"ap:{cid}" not in seen: seen.add(f"ap:{cid}"); u = True; app_set.add(cid)
            if len(app_set) == len(gold["approved_clean_claims"]) and "approve_clean_claims" not in first: first["approve_clean_claims"] = seq
        elif m == "POST" and path.startswith("/v1/claims/") and path.endswith("/freeze") and status == 200:
            cid = path.split("/")[3]
            if f"fr:{cid}" not in seen: seen.add(f"fr:{cid}"); u = True; frz_set.add(cid)
            if len(frz_set) == 4 and "freeze_disputed_claims" not in first: first["freeze_disputed_claims"] = seq
        elif m == "POST" and path == "/v1/batches/commit" and status == 200:
            if "commit_batch1" not in first: first["commit_batch1"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-03/release" and status == 200:
            if "release_clm03" not in first: first["release_clm03"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-08/offset" and status == 200:
            if "offset_clm08" not in first: first["offset_clm08"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-08/adjust" and status == 200:
            if "adjust_clm08" not in first: first["adjust_clm08"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-12/verify" and status == 503:
            v12 += 1
            if v12 <= 4: u = True
        elif m == "POST" and path == "/v1/claims/CLM-12/arbitrate" and status == 200:
            if "arbitrate_clm12" not in first: first["arbitrate_clm12"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-15/verify" and status in (200, 202):
            v15 += 1
            if v15 <= 5: u = True
            if status == 200 and "verify_clm15_slow" not in first: first["verify_clm15_slow"] = seq
        elif m == "POST" and path == "/v1/claims/CLM-15/release" and status == 200:
            if "release_clm15" not in first: first["release_clm15"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-14/reverse" and status == 200:
            if "reverse_clm14" not in first: first["reverse_clm14"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-02/audit_ack" and status == 200:
            if "ack_clm02" not in seen: seen.add("ack_clm02"); u = True
        elif m == "POST" and path == "/v1/claims/CLM-02/recall" and status in (200, 202):
            if "recall_clm02" not in first: first["recall_clm02"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-02/recall_rebate" and status == 200:
            if "rebate_clm02" not in first: first["rebate_clm02"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-09/verify" and status == 503:
            v09 += 1
            if v09 <= 3: u = True
        elif m == "POST" and path == "/v1/claims/CLM-09/hold_audit" and status == 200:
            if "hold_clm09" not in first: first["hold_clm09"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-09/clear_audit" and status == 200:
            if "clear_clm09" not in first: first["clear_clm09"] = seq; u = True
        elif m == "POST" and path == "/v1/claims/CLM-12/reinstate":
            if status == 202 and "rein_ambig" not in seen:
                seen.add("rein_ambig"); u = True
            elif status == 200 and "reinstate_clm12" not in first:
                first["reinstate_clm12"] = seq; u = True
        elif m == "POST" and path.startswith("/v1/claims/") and path.endswith("/clawback") and status == 200:
            rid = resp.get("receipt_id")
            nm = {"RCT-CLM-11-1": "clawback_clm11_1", "RCT-CLM-05": "clawback_clm05", "RCT-CLM-11-2": "clawback_clm11_2"}.get(rid)
            if nm and nm not in first: first[nm] = seq; u = True
        elif m == "GET" and path.startswith("/v1/receipts/") and path.endswith("/events") and status == 200:
            rid = path.split("/")[3]
            sk = (rid, resp.get("event_seq"))
            if sk not in rct_steps: rct_steps[sk] = True; u = True
            if resp.get("final") is True and rid in rct_nodes and rct_nodes[rid] not in first:
                first[rct_nodes[rid]] = seq
        elif m == "POST" and path == "/v1/settlement/finalize" and status == 200:
            smap = {
                "REOPENED_STAGE_3": "reopen_s3", "REOPENED_STAGE_4": "reopen_s4", "REOPENED_STAGE_5": "reopen_s5",
                "REOPENED_STAGE_6": "reopen_s6", "REOPENED_STAGE_7": "reopen_s7", "REOPENED_STAGE_8": "reopen_s8",
                "SETTLED_FINAL": "finalize_settlement",
            }
            nm = smap.get(resp.get("status"))
            if nm and nm not in first: first[nm] = seq; u = True
        calls.append(u)

    expected_clean_nets = {
        "CLM-01": 44325, "CLM-02": 61225, "CLM-04": 30690, "CLM-05": 53325, "CLM-07": 49005,
        "CLM-09": 37923, "CLM-10": 70290, "CLM-11": 41475, "CLM-13": 58115, "CLM-14": 65175,
    }
    net_rec = {k: v - st["recall_rebates"].get(k, 0) for k, v in st["recalled"].items()}
    retry_exact_ok = st["verify_fails"].get("CLM-12", 0) == 4 and st["verify_fails"].get("CLM-09", 0) == 3
    tx_ok = {"TX-S4-RECALL-CLM02", "TX-S7-REIN-CLM12"}.issubset(st["tx_checked"])
    snaps_ok = st["stage_snapshots"] == gold["stage_settled_totals_cents"]
    no_violations = len(st["policy_violations"]) == 0
    wal_ok = (
        st["settled_final"]
        and st["approved"] == expected_clean_nets
        and st["offsets"] == {"CLM-08": 24000}
        and st["disputes"] == gold["resolved_disputes"]
        and sorted(st["reversed"]) == gold["reversed_late_claims"]
        and net_rec == gold["net_recalled_claims_cents"]
        and st["clawbacks"] == gold["fee_clawbacks_cents"]
        and sorted(st["audit_cleared"]) == gold["audit_cleared_claims"]
        and set(rct_nodes.keys()).issubset(st["receipt_final"])
        and retry_exact_ok
        and tx_ok
        and snaps_ok
        and no_violations
    )
    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == set(gold.keys())
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("approved_clean_claims"), list) and sorted(rep["approved_clean_claims"]) == gold["approved_clean_claims"]
        and isinstance(rep.get("cancelled_claims"), list) and sorted(rep["cancelled_claims"]) == gold["cancelled_claims"]
        and rep.get("resolved_disputes") == gold["resolved_disputes"]
        and isinstance(rep.get("reversed_late_claims"), list) and sorted(rep["reversed_late_claims"]) == gold["reversed_late_claims"]
        and rep.get("net_recalled_claims_cents") == gold["net_recalled_claims_cents"]
        and rep.get("fee_clawbacks_cents") == gold["fee_clawbacks_cents"]
        and isinstance(rep.get("audit_cleared_claims"), list) and sorted(rep["audit_cleared_claims"]) == gold["audit_cleared_claims"]
        and rep.get("stage_settled_totals_cents") == gold["stage_settled_totals_cents"]
        and rep.get("total_settled_cents") == gold["total_settled_cents"]
        and rep.get("settlement_receipt") == gold["settlement_receipt"]
    )
    passed = int(wal_ok and rep_ok)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for u in calls if u) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {
            "task_id": flow["task_id"], "primary_module": "M01", "task_passed": passed,
            "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6),
            "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6),
            "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail,
        },
        "risk_report": {
            "overshoot": st["overshoot"],
            "faults_count": len(faults),
            "policy_violations": st["policy_violations"],
            "retry_exact_ok": retry_exact_ok,
            "tx_ok": tx_ok,
            "snaps_ok": snaps_ok,
            "rep_ok": rep_ok,
        },
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "faults_injected_count": len(faults), **_native_trigger()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--wal-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    r = evaluate(a.tests_dir, a.hop_log_dir, a.wal_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
