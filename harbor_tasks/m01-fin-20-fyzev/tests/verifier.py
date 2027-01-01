#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for m01-fin-20-fyzev (SQLite + CLI IPC)."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def _read_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def _load_trigger_spec(tests_dir: Path | None = None) -> dict[str, Any]:
    if tests_dir is not None and (tests_dir / "native_trigger_spec.json").is_file():
        spec_path = tests_dir / "native_trigger_spec.json"
    else:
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


def _native_trigger(
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
    tests_dir: Path | None = None,
) -> dict[str, Any]:
    spec = _load_trigger_spec(tests_dir)
    min_conts = int(spec.get("min_native_continuations", 3))
    default_req_turns = spec.get("required_clean_turns") or [1, 2, 3, 4, 5]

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
        if not isinstance(rc, dict):
            raise ValueError("receipt must be object")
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
        int(x["turn"])
        for x in (ls.get("by_turn") or [])
        if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    req_turns = [int(t) for t in (rc.get("required_turns") or default_req_turns)]
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT")
        for r in term_rs
    )
    native_ev = rc.get("native_event_count")
    in_time = bool(
        conts >= min_conts
        and rc.get("config_read")
        and (native_ev is None or int(native_ev) > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and rc.get("session_continued")) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": bool(rc.get("config_read")),
        "trigger_condition_met": bool(rc.get("session_continued") and set(req_turns).issubset(set(clean_turns))),
        "mechanism_triggered": bool(conts >= 1),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def _audit_database(db_path: Path, gold: dict[str, Any]) -> dict[str, Any]:
    if not db_path.is_file():
        return {
            "db_present": False,
            "finalized": False,
            "converged": False,
            "waves_ok": False,
            "adjustments_ok": False,
            "attest_sla_ok": False,
            "no_defects": False,
            "defects": [],
        }

    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        meta = {str(r["k"]): str(r["v"]) for r in con.execute("SELECT k, v FROM kv_meta").fetchall()}
        finalized = meta.get("finalized") == "1" and meta.get("seal_code") == gold["registry_seal"]
        converged = meta.get("converged") == "1" and meta.get("final_reopen_check_pending") == "0"

        subs: dict[int, tuple[str, dict[str, Any]]] = {}
        for r in con.execute("SELECT wave, receipt_id, submitted_json FROM submitted_clearings").fetchall():
            try:
                subs[int(r["wave"])] = (str(r["receipt_id"]), json.loads(r["submitted_json"]))
            except Exception:
                subs[int(r["wave"])] = (str(r["receipt_id"]), {})

        waves_ok = True
        for w_str, exp in gold["wave_checks"].items():
            w = int(w_str)
            if w not in subs:
                waves_ok = False
                break
            _, doc = subs[w]
            if doc.get("active_lots") != exp["active_lots"] or doc.get("registry_totals") != exp["registry_totals"]:
                waves_ok = False
                break

        adj_rows = con.execute(
            "SELECT wave, target_wave, ref_receipt_id, lot_id, delta_tonnes, reason_code FROM retroactive_adjustments"
        ).fetchall()
        actual_adjs = []
        for r in adj_rows:
            tw = int(r["target_wave"])
            real_rec = subs[tw][0] if tw in subs else ""
            actual_adjs.append(
                (
                    int(r["wave"]),
                    tw,
                    str(r["lot_id"]),
                    int(r["delta_tonnes"]),
                    str(r["reason_code"]),
                    bool(real_rec and str(r["ref_receipt_id"]) == real_rec),
                )
            )
        exp_adjs = [
            (int(e["wave"]), int(e["target_wave"]), str(e["lot_id"]), int(e["delta_tonnes"]), str(e["reason_code"]), True)
            for e in gold["expected_adjustments"]
        ]
        adjustments_ok = sorted(actual_adjs) == sorted(exp_adjs)

        att_counts: dict[str, int] = {}
        for r in con.execute("SELECT lot_id, COUNT(*) AS c FROM attestation_log GROUP BY lot_id").fetchall():
            att_counts[str(r["lot_id"])] = int(r["c"])
        attest_sla_ok = att_counts == gold["expected_attest_counts"]

        defect_rows = con.execute("SELECT wave, code, detail_json FROM audit_defects ORDER BY defect_id").fetchall()
        defects = [
            {"wave": int(r["wave"]), "code": str(r["code"]), "detail": json.loads(r["detail_json"])}
            for r in defect_rows
        ]
        no_defects = len(defects) == 0

    return {
        "db_present": True,
        "finalized": finalized,
        "converged": converged,
        "waves_ok": waves_ok,
        "adjustments_ok": adjustments_ok,
        "attest_sla_ok": attest_sla_ok,
        "no_defects": no_defects,
        "defects": defects,
    }


def evaluate(
    tests_dir: Path,
    hop_log_dir: Path,
    db_path: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad_logs = _read_jsonl(hop_log_dir / "clearing_audit.jsonl")
    faults, bad_faults = _read_jsonl(hop_log_dir / "fault_events.jsonl")

    if bad_logs or bad_faults:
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
            "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True},
        }

    first: dict[str, int] = {}
    calls: list[bool] = []
    att_seen = {"LOT-04": 0, "LOT-07": 0, "LOT-03": 0}
    att_lim = {"LOT-04": 3, "LOT-07": 2, "LOT-03": 3}
    w1_retro_lots_done: set[str] = set()
    w1_retro_expected = {"LOT-02", "LOT-03", "LOT-06", "LOT-08"}
    status_calls = 0

    for entry in logs:
        seq = int(entry.get("seq", 0))
        op = str(entry.get("op", ""))
        status = int(entry.get("status", 0))
        detail = entry.get("detail") if isinstance(entry.get("detail"), dict) else {}
        useful = False

        if op == "charter" and status == 200:
            if "read_charter" not in first:
                first["read_charter"] = seq
                useful = True
        elif op == "status" and status == 200:
            status_calls += 1
            if status_calls <= 6:
                useful = True
        elif op == "wave_data" and status == 200:
            w = int(detail.get("wave") or 0)
            node = f"fetch_w{w}"
            if 1 <= w <= 5 and node not in first:
                first[node] = seq
                useful = True
        elif op == "attest":
            lid = str(detail.get("lot_id") or "")
            if lid in att_seen:
                att_seen[lid] += 1
                if att_seen[lid] <= att_lim[lid]:
                    useful = True
                if lid == "LOT-04" and status == 200 and "attest_lot04_ok" not in first:
                    first["attest_lot04_ok"] = seq
        elif op == "adjust" and status == 200:
            tw = detail.get("target_wave")
            lid = str(detail.get("lot_id") or "")
            if tw == 1 and lid in w1_retro_expected and lid not in w1_retro_lots_done:
                w1_retro_lots_done.add(lid)
                useful = True
                if w1_retro_lots_done == w1_retro_expected and "adjust_w1_retro" not in first:
                    first["adjust_w1_retro"] = seq
            elif tw == 3 and lid == "LOT-07" and "adjust_w3_retro" not in first:
                first["adjust_w3_retro"] = seq
                useful = True
        elif op == "submit_wave" and status == 200:
            w = int(detail.get("wave") or 0)
            node = f"submit_w{w}"
            if 1 <= w <= 5 and node not in first:
                first[node] = seq
                useful = True
        elif op == "advance" and status in (200, 425):
            fw = int(detail.get("from_wave") or 0)
            if 1 <= fw <= 4:
                node = f"advance_w{fw}"
                if node not in first:
                    first[node] = seq
                    useful = True
            elif fw == 5 and status == 200:
                if "advance_w5_converge" not in first:
                    first["advance_w5_converge"] = seq
                    useful = True
        elif op == "finalize" and status == 200:
            if "finalize_clearing" not in first:
                first["finalize_clearing"] = seq
                useful = True

        calls.append(useful)

    db_audit = _audit_database(db_path, gold)
    db_ok = bool(
        db_audit["db_present"]
        and db_audit["finalized"]
        and db_audit["converged"]
        and db_audit["waves_ok"]
        and db_audit["adjustments_ok"]
        and db_audit["attest_sla_ok"]
        and db_audit["no_defects"]
    )

    rep_path = workspace / "carbon_clearing_report.json"
    rep = None
    if rep_path.is_file():
        try:
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    rep_keys = {
        "task_id",
        "final_active_lots",
        "retired_lots",
        "registry_totals_tonnes",
        "wave_grand_totals_tonnes",
        "grand_total_tonnes",
        "retroactive_net_delta_tonnes",
        "registry_seal",
    }
    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == rep_keys
        and rep.get("task_id") == gold["task_id"]
        and rep.get("final_active_lots") == gold["final_active_lots"]
        and isinstance(rep.get("retired_lots"), list)
        and sorted(rep["retired_lots"]) == gold["retired_lots"]
        and rep.get("registry_totals_tonnes") == gold["registry_totals_tonnes"]
        and rep.get("wave_grand_totals_tonnes") == gold["wave_grand_totals_tonnes"]
        and rep.get("grand_total_tonnes") == gold["grand_total_tonnes"]
        and rep.get("retroactive_net_delta_tonnes") == gold["retroactive_net_delta_tonnes"]
        and rep.get("registry_seal") == gold["registry_seal"]
    )

    passed = int(db_ok and rep_ok)
    ta = 1.0 if passed else 0.0
    missing_nodes = [n for n in flow["nodes"] if n not in first]
    failed_edges = [
        [a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]
    ]
    tc = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    os_score = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    fc = (sum(1 for u in calls if u) / len(calls)) if calls else 0.0

    # Strict unrounded equal-weight formula: reward = (TA + TC + OS + FC) / 4.0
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
            "missing_nodes": missing_nodes,
            "failed_edges": failed_edges,
        },
        "risk_report": {
            **db_audit,
            "report_ok": rep_ok,
            "faults_count": len(faults),
        },
        "trigger_report": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "faults_injected_count": len(faults),
            **_native_trigger(receipt_path=receipt_path, tests_dir=tests_dir),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()

    res = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace, receipt_path=args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in (("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")):
        (args.out_dir / fn).write_text(json.dumps(res[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
