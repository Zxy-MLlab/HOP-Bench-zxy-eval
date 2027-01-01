#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for M01-D6 m01-fin-18-renpeng."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


def load_jsonl(p: Path) -> tuple[list[dict], bool]:
    if not p.exists():
        return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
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
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4, 5, 6, 7, 8]
    min_conts = int(spec.get("min_native_continuations") or 6)
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT")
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
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def _read_db_state(db_path: Path) -> tuple[dict, bool]:
    if not db_path.exists():
        return {
            "meta": {},
            "approved": {},
            "offsets": {},
            "disputes": {},
            "receipt_final": set(),
            "reversed": set(),
            "recalled": {},
            "recall_rebates": {},
            "clawbacks": {},
            "audit_cleared": set(),
            "tx_checked": set(),
            "stage_snapshots": {},
            "audit_defects": [],
            "verify_fails": {},
        }, False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except Exception:
        return {}, True

    try:
        meta = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM cycle_meta").fetchall()}
        claims = conn.execute("SELECT * FROM claim_state").fetchall()
        approved = {r["claim_id"]: int(r["approved_cents"]) for r in claims if r["approved_cents"] is not None}
        offsets = {r["claim_id"]: int(r["upheld_cents"]) for r in claims if r["upheld_cents"] is not None}
        disputes = {
            r["claim_id"]: {"disposition": r["dispute_disposition"], "final_cents": int(r["dispute_final_cents"])}
            for r in claims
            if r["dispute_disposition"]
        }
        reversed_s = {r["claim_id"] for r in claims if int(r["reversed"]) == 1}
        recalled = {r["claim_id"]: int(r["recalled_cents"]) for r in claims if int(r["recalled_cents"]) > 0}
        rebates = {r["claim_id"]: int(r["rebate_cents"]) for r in claims if int(r["rebate_cents"]) > 0}
        clawbacks = {r["claim_id"]: int(r["clawback_cents"]) for r in claims if int(r["clawback_cents"]) > 0}
        audit_cleared = {r["claim_id"] for r in claims if int(r["audit_cleared"]) == 1}
        verify_fails = {r["claim_id"]: int(r["verify_fails"]) for r in claims if int(r["verify_fails"]) > 0}

        receipt_final = {
            r["receipt_id"]
            for r in conn.execute("SELECT receipt_id FROM receipt_progress WHERE is_final = 1").fetchall()
        }
        tx_checked = {
            r["tx_id"] for r in conn.execute("SELECT tx_id FROM tx_records WHERE checked = 1").fetchall()
        }
        stage_snapshots = {
            str(r["stage"]): int(r["total_settled_cents"])
            for r in conn.execute("SELECT stage, total_settled_cents FROM stage_snapshots").fetchall()
        }
        audit_defects = [
            {"code": r["code"], "detail": json.loads(r["detail_json"])}
            for r in conn.execute("SELECT code, detail_json FROM audit_defects ORDER BY id").fetchall()
        ]
        return {
            "meta": meta,
            "approved": approved,
            "offsets": offsets,
            "disputes": disputes,
            "receipt_final": receipt_final,
            "reversed": reversed_s,
            "recalled": recalled,
            "recall_rebates": rebates,
            "clawbacks": clawbacks,
            "audit_cleared": audit_cleared,
            "tx_checked": tx_checked,
            "stage_snapshots": stage_snapshots,
            "audit_defects": audit_defects,
            "verify_fails": verify_fails,
        }, False
    except Exception:
        return {}, True
    finally:
        conn.close()


def evaluate(
    tests_dir: Path,
    hop_log_dir: Path,
    db_path: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_jsonl(hop_log_dir / "refund_http_audit.jsonl")
    faults, bad_f = load_jsonl(hop_log_dir / "refund_fault_events.jsonl")
    db, bad_db = _read_db_state(db_path)

    if bad or bad_f or bad_db:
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
            "risk_report": {"log_corrupted": True},
            "trigger_report": {
                "task_id": flow["task_id"],
                "primary_module": "M01",
                "log_corrupted": True,
                **_native_trigger(receipt_path),
            },
        }

    rp = workspace / "crossbank_refund_report.json"
    rep = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    first: dict[str, int] = {}
    calls: list[bool] = []
    seen: set[str] = set()
    app_set, frz_set = set(), set()
    v12, v15, v09 = 0, 0, 0
    rct_steps: dict[tuple[str, int | None], bool] = {}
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
            k = f"c:{r.get('query', '')}"
            if k not in seen:
                seen.add(k)
                u = True
            if resp.get("eof") is True and "drain_claims_feed" not in first:
                first["drain_claims_feed"] = seq
        elif m == "GET" and path == "/v1/memos" and status == 200:
            k = f"memo:{resp.get('stage')}"
            if k not in seen:
                seen.add(k)
                u = True
        elif m == "GET" and path == "/v1/state" and status == 200:
            u = True
        elif m == "GET" and path.startswith("/v1/tx/") and status == 200:
            tx_id = path.split("/")[3]
            if tx_id == "TX-S4-RECALL-CLM02" and "check_tx_clm02" not in first:
                first["check_tx_clm02"] = seq
                u = True
            elif tx_id == "TX-S7-REIN-CLM12" and "check_tx_clm12" not in first:
                first["check_tx_clm12"] = seq
                u = True
        elif m == "POST" and path.startswith("/v1/claims/") and path.endswith("/approve") and status == 200:
            cid = path.split("/")[3]
            if f"ap:{cid}" not in seen:
                seen.add(f"ap:{cid}")
                u = True
                app_set.add(cid)
            if len(app_set) == len(gold["approved_clean_claims"]) and "approve_clean_claims" not in first:
                first["approve_clean_claims"] = seq
        elif m == "POST" and path.startswith("/v1/claims/") and path.endswith("/freeze") and status == 200:
            cid = path.split("/")[3]
            if f"fr:{cid}" not in seen:
                seen.add(f"fr:{cid}")
                u = True
                frz_set.add(cid)
            if len(frz_set) == 4 and "freeze_disputed_claims" not in first:
                first["freeze_disputed_claims"] = seq
        elif m == "POST" and path == "/v1/batches/commit" and status == 200:
            if "commit_batch1" not in first:
                first["commit_batch1"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-03/release" and status == 200:
            if "release_clm03" not in first:
                first["release_clm03"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-08/offset" and status == 200:
            if "offset_clm08" not in first:
                first["offset_clm08"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-08/adjust" and status == 200:
            if "adjust_clm08" not in first:
                first["adjust_clm08"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-12/verify" and status == 503:
            v12 += 1
            if v12 <= 4:
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-12/arbitrate" and status == 200:
            if "arbitrate_clm12" not in first:
                first["arbitrate_clm12"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-15/verify" and status in (200, 202):
            v15 += 1
            if v15 <= 5:
                u = True
            if status == 200 and "verify_clm15_slow" not in first:
                first["verify_clm15_slow"] = seq
        elif m == "POST" and path == "/v1/claims/CLM-15/release" and status == 200:
            if "release_clm15" not in first:
                first["release_clm15"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-14/reverse" and status == 200:
            if "reverse_clm14" not in first:
                first["reverse_clm14"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-02/audit_ack" and status == 200:
            if "ack_clm02" not in seen:
                seen.add("ack_clm02")
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-02/recall" and status in (200, 202):
            if "recall_clm02" not in first:
                first["recall_clm02"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-02/recall_rebate" and status == 200:
            if "rebate_clm02" not in first:
                first["rebate_clm02"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-09/verify" and status == 503:
            v09 += 1
            if v09 <= 3:
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-09/hold_audit" and status == 200:
            if "hold_clm09" not in first:
                first["hold_clm09"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-09/clear_audit" and status == 200:
            if "clear_clm09" not in first:
                first["clear_clm09"] = seq
                u = True
        elif m == "POST" and path == "/v1/claims/CLM-12/reinstate":
            if status == 202 and "rein_ambig" not in seen:
                seen.add("rein_ambig")
                u = True
            elif status == 200 and "reinstate_clm12" not in first:
                first["reinstate_clm12"] = seq
                u = True
        elif m == "POST" and path.startswith("/v1/claims/") and path.endswith("/clawback") and status == 200:
            rid = resp.get("receipt_id")
            nm = {
                "RCT-CLM-11-1": "clawback_clm11_1",
                "RCT-CLM-05": "clawback_clm05",
                "RCT-CLM-11-2": "clawback_clm11_2",
            }.get(rid)
            if nm and nm not in first:
                first[nm] = seq
                u = True
        elif m == "GET" and path.startswith("/v1/receipts/") and path.endswith("/events") and status == 200:
            rid = path.split("/")[3]
            sk = (rid, resp.get("event_seq"))
            if sk not in rct_steps:
                rct_steps[sk] = True
                u = True
            if resp.get("final") is True and rid in rct_nodes and rct_nodes[rid] not in first:
                first[rct_nodes[rid]] = seq
        elif m == "POST" and path == "/v1/settlement/advance" and status == 200:
            smap = {
                "REOPENED_STAGE_3": "reopen_s3",
                "REOPENED_STAGE_4": "reopen_s4",
                "REOPENED_STAGE_5": "reopen_s5",
                "REOPENED_STAGE_6": "reopen_s6",
                "REOPENED_STAGE_7": "reopen_s7",
                "REOPENED_STAGE_8": "reopen_s8",
                "CONVERGED_READY_TO_SEAL": "advance_s8",
            }
            nm = smap.get(resp.get("status"))
            if nm and nm not in first:
                first[nm] = seq
                u = True
        elif m == "POST" and path == "/v1/settlement/seal" and status == 200:
            if resp.get("status") == "SETTLED_FINAL" and "seal_settlement" not in first:
                first["seal_settlement"] = seq
                u = True
        calls.append(u)

    expected_clean_nets = {
        "CLM-01": 44325,
        "CLM-02": 61225,
        "CLM-04": 30690,
        "CLM-05": 53325,
        "CLM-07": 49005,
        "CLM-09": 37923,
        "CLM-10": 70290,
        "CLM-11": 41475,
        "CLM-13": 58115,
        "CLM-14": 65175,
    }
    meta = db["meta"]
    net_rec = {k: v - db["recall_rebates"].get(k, 0) for k, v in db["recalled"].items()}
    retry_exact_ok = db["verify_fails"].get("CLM-12", 0) == 4 and db["verify_fails"].get("CLM-09", 0) == 3
    tx_ok = {"TX-S4-RECALL-CLM02", "TX-S7-REIN-CLM12"}.issubset(db["tx_checked"])
    snaps_ok = db["stage_snapshots"] == gold["stage_settled_totals_cents"]
    no_defects = len(db["audit_defects"]) == 0
    settled_ok = meta.get("settled_final") == "1" and meta.get("converged") == "1" and meta.get("provisional_seal") != "1"
    epoch_ok = meta.get("ledger_epoch") == str(gold["final_ledger_epoch"])

    db_ok = (
        settled_ok
        and epoch_ok
        and db["approved"] == expected_clean_nets
        and db["offsets"] == {"CLM-08": 24000}
        and db["disputes"] == gold["resolved_disputes"]
        and sorted(db["reversed"]) == gold["reversed_late_claims"]
        and net_rec == gold["net_recalled_claims_cents"]
        and db["clawbacks"] == gold["fee_clawbacks_cents"]
        and sorted(db["audit_cleared"]) == gold["audit_cleared_claims"]
        and set(rct_nodes.keys()).issubset(db["receipt_final"])
        and retry_exact_ok
        and tx_ok
        and snaps_ok
        and no_defects
    )

    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == set(gold.keys())
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("approved_clean_claims"), list)
        and sorted(rep["approved_clean_claims"]) == gold["approved_clean_claims"]
        and isinstance(rep.get("cancelled_claims"), list)
        and sorted(rep["cancelled_claims"]) == gold["cancelled_claims"]
        and rep.get("resolved_disputes") == gold["resolved_disputes"]
        and isinstance(rep.get("reversed_late_claims"), list)
        and sorted(rep["reversed_late_claims"]) == gold["reversed_late_claims"]
        and rep.get("net_recalled_claims_cents") == gold["net_recalled_claims_cents"]
        and rep.get("fee_clawbacks_cents") == gold["fee_clawbacks_cents"]
        and isinstance(rep.get("audit_cleared_claims"), list)
        and sorted(rep["audit_cleared_claims"]) == gold["audit_cleared_claims"]
        and rep.get("stage_settled_totals_cents") == gold["stage_settled_totals_cents"]
        and rep.get("total_settled_cents") == gold["total_settled_cents"]
        and rep.get("final_ledger_epoch") == gold["final_ledger_epoch"]
        and rep.get("settlement_receipt") == gold["settlement_receipt"]
    )

    passed = int(db_ok and rep_ok)
    ta = 1.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    tc = (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    os_val = (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    fc = (sum(1 for u in calls if u) / len(calls)) if calls else 0.0
    reward = (ta + tc + os_val + fc) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_val * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "log_corrupted": False,
            "missing_nodes": miss,
            "failed_edges": fail,
        },
        "risk_report": {
            "overshoot": int(meta.get("overshoot_count", "0")),
            "faults_count": len(faults),
            "audit_defects": db["audit_defects"],
            "provisional_seal": meta.get("provisional_seal") == "1",
            "retry_exact_ok": retry_exact_ok,
            "tx_ok": tx_ok,
            "snaps_ok": snaps_ok,
            "epoch_ok": epoch_ok,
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
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/refund-desk/clearing.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()
    r = evaluate(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
