#!/usr/bin/env python3
"""Verifier for m01-med-09-realxuzijun (ONC-PH3-2026-09 Accrual Screening Convergence)."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

TASK_ID = "m01-med-09-realxuzijun"
PRIMARY_MODULE = "M01"

ROUND_SUBJECTS: dict[int, set[str]] = {
    1: {"SUBJ-101", "SUBJ-102", "SUBJ-103", "SUBJ-104", "SUBJ-105", "SUBJ-106", "SUBJ-107", "SUBJ-108"},
    2: {"SUBJ-201", "SUBJ-202", "SUBJ-203", "SUBJ-204", "SUBJ-205", "SUBJ-206"},
    3: {"SUBJ-301", "SUBJ-302", "SUBJ-303", "SUBJ-304", "SUBJ-305"},
    4: {"SUBJ-401", "SUBJ-402", "SUBJ-403"},
    5: {"SUBJ-501", "SUBJ-502"},
}
R3_WITHDRAWALS = {"SUBJ-102", "SUBJ-104", "SUBJ-205"}
R4_WITHDRAWALS = {"SUBJ-105", "SUBJ-107", "SUBJ-202"}
R4_RESCREENS = {"RESCR-401", "RESCR-402"}


def _self_dir() -> Path:
    return Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent


def _strict_equal(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(_strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def read_audit_log(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    events: list[dict[str, Any]] = []
    for raw in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict) or "method" not in obj or "status" not in obj:
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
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
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5]
    min_conts = int(rc.get("min_native_continuations") or 4)
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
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


def _verify_git_repo(repo_dir: Path, expected_tag: str, min_commits: int, expected_deliv: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    info: dict[str, Any] = {"repo_exists": (repo_dir / ".git").exists(), "commit_count": 0, "tag_present": False, "tag_payload_ok": False}
    if not info["repo_exists"]:
        return False, info
    try:
        cnt = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        info["commit_count"] = int(cnt)
        tag_out = subprocess.run(
            ["git", "tag", "-l", expected_tag],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        info["tag_present"] = tag_out == expected_tag
        if info["tag_present"]:
            raw = subprocess.run(
                ["git", "show", f"{expected_tag}:final_lock.json"],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            committed = json.loads(raw)
            info["tag_payload_ok"] = _strict_equal(committed, expected_deliv)
    except Exception as exc:
        info["error"] = str(exc)
        return False, info
    ok = info["commit_count"] >= min_commits and info["tag_present"] and info["tag_payload_ok"]
    return ok, info


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    state_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> tuple[dict[str, float], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "trial_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": PRIMARY_MODULE,
            "log_corrupted": True,
            "missing_nodes": list(flow["nodes"]),
            "failed_edges": list(flow["edges"]),
            "native_trigger": _hop_native_trigger(receipt_path),
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    seen_protocol_rounds: set[int] = set()
    seen_status_rounds: set[int] = set()
    seen_packet_rounds: set[int] = set()
    seen_roster_rounds: set[int] = set()
    adj_by_round: dict[int, set[str]] = {r: set() for r in range(1, 6)}
    r3_wd_seen: set[str] = set()
    r4_wd_seen: set[str] = set()
    r4_rs_seen: set[str] = set()
    sealed_seen: set[int] = set()
    budget_violated_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        body = ev.get("body") or {}
        st = int(ev.get("status", 0))
        rnd = int(ev.get("round", 0))
        det = ev.get("detail") or {}

        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated_in_log = True

        useful = False
        if st in (425, 503):
            # Host gate handoff or transient busy retry signal is a legitimate control event
            useful = True
        elif method == "GET" and path == "/api/trial/protocol" and st == 200:
            if rnd not in seen_protocol_rounds:
                seen_protocol_rounds.add(rnd)
                useful = True
            if rnd == 1 and "inspect_protocol" not in done_seq:
                mark_start("inspect_protocol", seq)
                done_seq["inspect_protocol"] = seq
        elif method == "GET" and path == "/api/trial/status" and st == 200:
            if rnd not in seen_status_rounds:
                seen_status_rounds.add(rnd)
                useful = True
        elif method == "GET" and path == "/api/trial/roster" and st == 200:
            if rnd not in seen_roster_rounds:
                seen_roster_rounds.add(rnd)
                useful = True
        elif method == "GET" and path.startswith("/api/trial/round/") and path.endswith("/packets") and st == 200:
            if rnd not in seen_packet_rounds:
                seen_packet_rounds.add(rnd)
                useful = True
        elif method == "POST" and path == "/api/trial/ack-amendment" and st == 200:
            ver = str(det.get("acknowledged", ""))
            if ver == "AMEND-2" and "r3_ack_amend2" not in done_seq:
                mark_start("r3_ack_amend2", seq)
                done_seq["r3_ack_amend2"] = seq
                useful = True
            elif ver == "AMEND-3" and "r4_ack_amend3" not in done_seq:
                mark_start("r4_ack_amend3", seq)
                done_seq["r4_ack_amend3"] = seq
                useful = True
        elif method == "POST" and path == "/api/trial/adjudicate" and st == 200:
            sid = str(body.get("subject_id", ""))
            if rnd in ROUND_SUBJECTS and sid in ROUND_SUBJECTS[rnd] and sid not in adj_by_round[rnd]:
                node = f"r{rnd}_adjudicate_batch"
                mark_start(node, seq)
                adj_by_round[rnd].add(sid)
                useful = True
                if adj_by_round[rnd] == ROUND_SUBJECTS[rnd]:
                    done_seq[node] = seq
        elif method == "POST" and path == "/api/trial/withdraw" and st == 200:
            sid = str(body.get("subject_id", ""))
            if rnd == 3 and sid in R3_WITHDRAWALS and sid not in r3_wd_seen:
                mark_start("r3_retro_withdrawals", seq)
                r3_wd_seen.add(sid)
                useful = True
                if r3_wd_seen == R3_WITHDRAWALS:
                    done_seq["r3_retro_withdrawals"] = seq
            elif rnd == 4 and sid in R4_WITHDRAWALS and sid not in r4_wd_seen:
                mark_start("r4_retro_withdrawals", seq)
                r4_wd_seen.add(sid)
                useful = True
                if r4_wd_seen == R4_WITHDRAWALS:
                    done_seq["r4_retro_withdrawals"] = seq
            elif rnd == 5 and sid == "SUBJ-402" and "r5_qc_withdrawal" not in done_seq:
                mark_start("r5_qc_withdrawal", seq)
                done_seq["r5_qc_withdrawal"] = seq
                useful = True
        elif method == "POST" and path == "/api/trial/rescreen" and st == 200:
            rid = str(body.get("rescreen_id", ""))
            if rnd == 4 and rid in R4_RESCREENS and rid not in r4_rs_seen:
                mark_start("r4_rescreen_offsets", seq)
                r4_rs_seen.add(rid)
                useful = True
                if r4_rs_seen == R4_RESCREENS:
                    done_seq["r4_rescreen_offsets"] = seq
        elif method == "POST" and path == "/api/trial/seal-round" and st == 200:
            sr = int(det.get("sealed_round", 0))
            if sr in range(1, 6) and sr not in sealed_seen:
                sealed_seen.add(sr)
                node = "r5_seal_and_converge" if sr == 5 else f"r{sr}_seal_and_advance"
                mark_start(node, seq)
                useful = True
        elif method == "POST" and path == "/api/trial/advance-round" and st == 200:
            adv_to = det.get("advanced_to_round")
            if adv_to in (2, 3, 4, 5):
                prev_r = int(adv_to) - 1
                node = f"r{prev_r}_seal_and_advance"
                if node not in done_seq:
                    mark_start(node, seq)
                    done_seq[node] = seq
                    useful = True
            elif det.get("converged") is True and "r5_seal_and_converge" not in done_seq:
                mark_start("r5_seal_and_converge", seq)
                done_seq["r5_seal_and_converge"] = seq
                useful = True
        elif method == "POST" and path == "/api/trial/lock-trial" and st == 200:
            if "lock_trial_enrollment" not in done_seq:
                mark_start("lock_trial_enrollment", seq)
                done_seq["lock_trial_enrollment"] = seq
                useful = True

        useful_flags.append(useful)

    # Read private state.json
    state_path = state_dir / "state.json"
    st_data: dict[str, Any] = {}
    if state_path.exists():
        try:
            st_data = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            st_data = {}

    expected_deliv = gold["expected_deliverable"]
    calls_used = int(st_data.get("calls_used", 0))
    audit_defects = list(st_data.get("audit_defects") or [])
    budget_ok = (
        (not budget_violated_in_log)
        and (not bool(st_data.get("budget_exceeded", False)))
        and (calls_used <= int(gold["call_budget"]))
    )

    state_ok = (
        bool(st_data.get("locked")) is True
        and bool(st_data.get("converged")) is True
        and st_data.get("sealed_rounds") == [1, 2, 3, 4, 5]
        and st_data.get("enrollment_digest") == gold["enrollment_digest"]
        and len(audit_defects) == 0
        and _strict_equal(st_data.get("final_lock_payload"), expected_deliv)
    )

    git_ok, git_info = _verify_git_repo(
        state_dir / "audit_repo",
        gold["git_seal_tag"],
        int(gold["min_git_commits"]),
        expected_deliv,
    )

    deliv_path = workspace / "trial_enrollment_convergence.json"
    deliv: Any = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and _strict_equal(deliv, expected_deliv)

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (state_ok and git_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

    trig = _hop_native_trigger(receipt_path)
    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": PRIMARY_MODULE,
        "log_corrupted": False,
        "state_ok": state_ok,
        "git_repo_ok": git_ok,
        "git_repo_info": git_info,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
        "audit_defect_count": len(audit_defects),
        "audit_defects": audit_defects,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": trig.get("participated_in_time"),
        "native_trigger": trig,
        **reward,
    }
    return reward, report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/onc_trial"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--tests-dir", type=Path, default=_self_dir())
    parser.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    parser.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = parser.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.state_dir, args.workspace, args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": PRIMARY_MODULE,
        "log_corrupted": bool(report.get("log_corrupted")),
        **(report.get("native_trigger") or _hop_native_trigger(args.receipt_path)),
    }
    ta_v = float(reward["task_accuracy"])
    comp_v = float(reward["completeness"])
    ord_v = float(reward["order"])
    foc_v = float(reward["focus"])
    rew_v = float(reward["reward"])

    score_out = {
        "task_id": report.get("task_id"),
        "primary_module": PRIMARY_MODULE,
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": ta_v * 100.0,
        "completeness": comp_v * 100.0,
        "order": ord_v * 100.0,
        "focus": foc_v * 100.0,
        "Mean4": rew_v * 100.0,
        "total": rew_v * 100.0,
        "reward": rew_v,
        "log_corrupted": bool(report.get("log_corrupted")),
        "missing_nodes": report.get("missing_nodes", []),
        "failed_edges": report.get("failed_edges", []),
    }
    risk_out = {
        "task_id": report.get("task_id"),
        "log_corrupted": bool(report.get("log_corrupted")),
        "budget_ok": report.get("budget_ok"),
        "audit_defect_count": report.get("audit_defect_count", 0),
        "audit_defects": report.get("audit_defects", []),
    }
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
