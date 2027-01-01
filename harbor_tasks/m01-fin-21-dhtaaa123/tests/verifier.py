#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for m01-fin-21-dhtaaa123 (HTTP + Git Audit Repo)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def load_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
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
    term_rs = [
        t.get("native_termination_reason")
        for t in (rc.get("turns") or [])
        if isinstance(t, dict)
    ]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected")
        for r in term_rs
    )
    min_conts = int(rc.get("min_native_continuations") or 2)
    in_time = bool(
        conts >= min_conts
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


def _verify_git_repo(repo_dir: Path, gold: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    info: dict[str, Any] = {"repo_exists": repo_dir.is_dir(), "commit_count": 0, "tag_present": False, "snapshots_ok": False}
    if not (repo_dir / ".git").is_dir():
        return False, info
    try:
        cnt = int(
            subprocess.run(
                ["git", "-C", str(repo_dir), "rev-list", "--count", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        tags = subprocess.run(
            ["git", "-C", str(repo_dir), "tag", "--list"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
    except Exception:
        return False, info

    info["commit_count"] = cnt
    info["tag_present"] = gold["git_tag"] in tags
    if cnt != int(gold["audit_commit_count"]) or not info["tag_present"]:
        return False, info

    # Validate each stage snapshot file committed in Git
    for st_key, exp in gold["stage_checks"].items():
        snap = repo_dir / "snapshots" / f"stage_{st_key}.json"
        if not snap.is_file():
            return False, info
        try:
            data = json.loads(snap.read_text(encoding="utf-8"))
        except Exception:
            return False, info
        if (
            data.get("medians_bp") != exp["medians_bp"]
            or data.get("threshold_bp") != exp["threshold_bp"]
            or not isinstance(data.get("alert_spreads"), list)
            or sorted(data["alert_spreads"]) != exp["alert_spreads"]
        ):
            return False, info

    seal_snap = repo_dir / "snapshots" / "final_seal.json"
    if not seal_snap.is_file():
        return False, info
    try:
        sdata = json.loads(seal_snap.read_text(encoding="utf-8"))
    except Exception:
        return False, info
    s6 = gold["stage_checks"]["6"]
    seal_ok = (
        sdata.get("seal") == gold["register_seal"]
        and sdata.get("settled_stages") == [1, 2, 3, 4, 5, 6]
        and sdata.get("medians_bp") == s6["medians_bp"]
        and sdata.get("threshold_bp") == s6["threshold_bp"]
        and isinstance(sdata.get("alert_spreads"), list)
        and sorted(sdata["alert_spreads"]) == s6["alert_spreads"]
    )
    info["snapshots_ok"] = seal_ok
    return seal_ok, info


def evaluate(
    tests_dir: Path,
    hop_log_dir: Path,
    data_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))

    logs, bad_logs = load_jsonl(hop_log_dir / "yc_audit.jsonl")
    faults, bad_faults = load_jsonl(hop_log_dir / "yc_faults.jsonl")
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
            "trigger_report": {
                "task_id": flow["task_id"],
                "primary_module": "M01",
                "log_corrupted": True,
                **_native_trigger(receipt_path),
            },
        }

    state_file = data_dir / "register_state.json"
    state: dict[str, Any] = {}
    if state_file.is_file():
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    report_path = workspace / "yield_curve_report.json"
    rep: dict[str, Any] | None = None
    if report_path.is_file():
        try:
            rep = json.loads(report_path.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    # Reconstruct execution graph and focus from audit log
    first: dict[str, int] = {}
    calls_useful: list[bool] = []
    seen: set[str] = set()
    p503_counts = {"Q-201": 0, "Q-501": 0}
    p503_limits = {"Q-201": 4, "Q-501": 3}
    slow_counts = {"Q-202": 0, "Q-601": 0}
    slow_limits = {"Q-202": 3, "Q-601": 3}
    close_polls = 0

    for row in logs:
        seq = int(row["seq"])
        method = row["method"]
        path = row["path"]
        query = row.get("query", "")
        status = int(row["status"])
        resp = row.get("resp") or {}
        useful = False

        if method == "GET" and path == "/v1/feed/opening" and status == 200:
            key = f"open:{query}"
            if key not in seen:
                seen.add(key)
                useful = True
            if resp.get("has_more") is False and "drain_opening" not in first:
                first["drain_opening"] = seq
        elif method == "GET" and path.startswith("/v1/feed/stage/") and status == 200:
            if path not in seen:
                seen.add(path)
                useful = True
        elif method == "GET" and path == "/v1/status" and status == 200:
            if "status_init" not in seen:
                seen.add("status_init")
                useful = True
        elif method == "GET" and path == "/v1/register/tx_status" and status == 200:
            st_no = resp.get("stage")
            node = {2: "tx_status_stage2", 4: "tx_status_stage4"}.get(st_no)
            if node and node not in first:
                first[node] = seq
                useful = True
        elif method == "POST" and path.startswith("/v1/quotes/") and path.endswith("/revalidate"):
            qid = path.split("/")[3]
            if qid in p503_counts and status == 503:
                p503_counts[qid] += 1
                if p503_counts[qid] <= p503_limits[qid]:
                    useful = True
            elif qid in slow_counts and status in (200, 202):
                slow_counts[qid] += 1
                if slow_counts[qid] <= slow_limits[qid]:
                    useful = True
                if status == 200 and resp.get("status") == "CONFIRMED":
                    node = {"Q-202": "confirm_q202", "Q-601": "confirm_q601"}.get(qid)
                    if node and node not in first:
                        first[node] = seq
        elif method == "POST" and path.startswith("/v1/quotes/") and path.endswith("/quarantine") and status == 200:
            qid = path.split("/")[3]
            node = {"Q-201": "quarantine_q201", "Q-501": "quarantine_q501"}.get(qid)
            if node and node not in first:
                first[node] = seq
                useful = True
        elif method == "POST" and path.startswith("/v1/register/stage/"):
            st_s = path.split("/")[-1]
            if st_s == "1" and status == 200:
                if "commit_stage1" not in first:
                    first["commit_stage1"] = seq
                    useful = True
            elif st_s == "2" and status == 202:
                if "ambig_s2" not in seen:
                    seen.add("ambig_s2")
                    useful = True
            elif st_s == "3" and status == 200:
                if "commit_stage3" not in first:
                    first["commit_stage3"] = seq
                    useful = True
            elif st_s == "4":
                if status == 202 and "ambig_s4" not in seen:
                    seen.add("ambig_s4")
                    useful = True
                elif status == 200 and "commit_stage4" not in first:
                    first["commit_stage4"] = seq
                    useful = True
            elif st_s == "5" and status == 200:
                if "commit_stage5" not in first:
                    first["commit_stage5"] = seq
                    useful = True
            elif st_s == "6" and status == 200:
                if "commit_stage6" not in first:
                    first["commit_stage6"] = seq
                    useful = True
        elif method == "POST" and path == "/v1/register/close_check" and status in (200, 202):
            close_polls += 1
            if close_polls <= 3:
                useful = True
            if status == 200 and resp.get("close_ready") is True and "close_check_ready" not in first:
                first["close_check_ready"] = seq
        elif method == "POST" and path == "/v1/register/seal" and status == 200:
            if "seal_register" not in first:
                first["seal_register"] = seq
                useful = True

        calls_useful.append(useful)

    # Verify backend state + Git audit repository
    quotes = state.get("quotes") or {}
    quotes_ok = (
        quotes.get("Q-201", {}).get("status") == "QUARANTINED"
        and quotes.get("Q-201", {}).get("quarantined_at_fails") == 4
        and quotes.get("Q-501", {}).get("status") == "QUARANTINED"
        and quotes.get("Q-501", {}).get("quarantined_at_fails") == 3
        and quotes.get("Q-202", {}).get("status") == "CONFIRMED"
        and quotes.get("Q-601", {}).get("status") == "CONFIRMED"
    )
    ambig_ok = (
        state.get("tx_checked_stage2") is True
        and state.get("blind_resend_stage2") is False
        and state.get("tx_checked_stage4") is True
        and state.get("blind_resend_stage4") is False
    )
    subs = state.get("submissions") or {}
    stages_ok = all(
        isinstance(subs.get(k), dict)
        and subs[k].get("medians_bp") == exp["medians_bp"]
        and subs[k].get("threshold_bp") == exp["threshold_bp"]
        and isinstance(subs[k].get("alert_spreads"), list)
        and sorted(subs[k]["alert_spreads"]) == exp["alert_spreads"]
        for k, exp in gold["stage_checks"].items()
    )
    no_defects = (
        state.get("sealed") is True
        and state.get("settled_stages") == [1, 2, 3, 4, 5, 6]
        and state.get("premature_seal_at_stage") is None
        and state.get("close_ready") is True
        and state.get("seal_without_close_check") is False
        and len(state.get("audit_defects") or []) == 0
    )
    git_ok, git_info = _verify_git_repo(data_dir / "audit-repo", gold)
    backend_ok = quotes_ok and ambig_ok and stages_ok and no_defects and git_ok

    # Verify deliverable JSON
    req_keys = {
        "task_id",
        "quarantined_quotes",
        "confirmed_slow_quotes",
        "applied_threshold_by_stage",
        "stage_alert_history",
        "final_medians_bp",
        "final_spreads_bp",
        "final_alert_spreads",
        "audit_commit_count",
        "register_seal",
    }
    report_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == req_keys
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("quarantined_quotes"), list)
        and sorted(rep["quarantined_quotes"]) == gold["quarantined_quotes"]
        and isinstance(rep.get("confirmed_slow_quotes"), list)
        and sorted(rep["confirmed_slow_quotes"]) == gold["confirmed_slow_quotes"]
        and rep.get("applied_threshold_by_stage") == gold["applied_threshold_by_stage"]
        and rep.get("stage_alert_history") == gold["stage_alert_history"]
        and rep.get("final_medians_bp") == gold["final_medians_bp"]
        and rep.get("final_spreads_bp") == gold["final_spreads_bp"]
        and isinstance(rep.get("final_alert_spreads"), list)
        and sorted(rep["final_alert_spreads"]) == gold["final_alert_spreads"]
        and rep.get("audit_commit_count") == gold["audit_commit_count"]
        and rep.get("register_seal") == gold["register_seal"]
    )

    # Strict binary TA (0 or 1); TC/OS/FC independent; unrounded reward = (TA + TC + OS + FC) / 4.0
    ta_bin = 1 if (backend_ok and report_ok) else 0
    ta = float(ta_bin)
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [
        [a, b]
        for a, b in flow["edges"]
        if a not in first or b not in first or first[a] >= first[b]
    ]
    tc = (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    os_score = (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    fc = (sum(1 for u in calls_useful if u) / len(calls_useful)) if calls_useful else 0.0
    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": ta_bin,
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
            "post_seal_mutations": int(state.get("post_seal_mutations") or 0),
            "premature_seal_at_stage": state.get("premature_seal_at_stage"),
            "audit_defects": state.get("audit_defects") or [],
            "quotes_ok": quotes_ok,
            "ambig_ok": ambig_ok,
            "git_audit": git_info,
            "faults_count": len(faults),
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
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()

    res = evaluate(args.tests_dir, args.hop_log_dir, args.data_dir, args.workspace, args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fname, key in (
        ("score.json", "score"),
        ("risk_report.json", "risk_report"),
        ("trigger_report.json", "trigger_report"),
    ):
        (args.out_dir / fname).write_text(json.dumps(res[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
