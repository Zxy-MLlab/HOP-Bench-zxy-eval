#!/usr/bin/env python3
"""Verifier for m01-fin-16-kindness-7 (Acquiring Bank Multi-Branch Refund Clearing & Git Audit)."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

TASK_ID = "m01-fin-16-kindness-7"
PRIMARY_MODULE = "M01"
BRANCHES = ("M-NORTH", "M-SOUTH", "M-EAST")
REPORT_KEYS = {"seal_tag", "seal_commit", "branch_commit_counts", "branches", "all_recalls"}


def _self_dir() -> Path:
    return Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _strict_equal(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(_strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def _read_audit_trace(audit_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not audit_path.exists():
        return [], False
    events: list[dict[str, Any]] = []
    for raw in audit_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            return events, True
        if (
            not isinstance(obj, dict)
            or not isinstance(obj.get("seq"), int)
            or not isinstance(obj.get("method"), str)
            or not isinstance(obj.get("path"), str)
            or not isinstance(obj.get("status"), int)
            or not isinstance(obj.get("nodes"), list)
            or not isinstance(obj.get("useful"), bool)
        ):
            return events, True
        events.append(obj)
    return events, False


def _verify_git_repo(repo_dir: Path, expected_seal_commit: str | None, expected_counts: dict[str, int]) -> tuple[bool, list[str]]:
    errors: list[str] = []
    if not (repo_dir / ".git").exists():
        return False, ["git_repo_missing"]

    def _git(*args: str) -> tuple[int, str]:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
        )
        return proc.returncode, proc.stdout.strip()

    rc, tag_sha = _git("rev-list", "-n", "1", "settlement-final")
    if rc != 0 or not tag_sha:
        errors.append("missing_settlement_final_tag")
    elif not expected_seal_commit or tag_sha != expected_seal_commit:
        errors.append("seal_tag_commit_mismatch")

    for branch in BRANCHES:
        rc_b, out_b = _git("log", branch, "--pretty=format:%s")
        if rc_b != 0:
            errors.append(f"missing_git_branch_{branch}")
            continue
        branch_commits = [ln for ln in out_b.splitlines() if ln.startswith("wave-") and f": commit {branch}" in ln]
        if len(branch_commits) != expected_counts[branch]:
            errors.append(f"git_commit_count_mismatch_{branch}:{len(branch_commits)}!={expected_counts[branch]}")

    return len(errors) == 0, errors


def evaluate_native_trigger(receipt_path: Path) -> dict[str, Any]:
    if not receipt_path.is_file():
        return {
            "task_id": TASK_ID,
            "primary_module": PRIMARY_MODULE,
            "scope": "service_control",
            "native_harness_verified": False,
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "trigger_count": None,
            "reason": "no_host_receipt",
        }
    try:
        rc = _load_json(receipt_path)
    except Exception:
        return {
            "task_id": TASK_ID,
            "primary_module": PRIMARY_MODULE,
            "scope": "corrupted_receipt",
            "native_harness_verified": False,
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
    clean_turns = sorted(
        int(x["turn"]) for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    req_turns = [int(t) for t in (rc.get("required_turns") or [1, 2, 3, 4, 5])]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= 4
        and cfg_read
        and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "task_id": TASK_ID,
        "primary_module": PRIMARY_MODULE,
        "scope": "observed_session",
        "native_harness_verified": in_time,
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


def evaluate(
    state_dir: Path,
    audit_path: Path,
    workspace: Path,
    receipt_path: Path,
) -> dict[str, Any]:
    here = _self_dir()
    gold = _load_json(here / "ground_truth.json")
    flow = _load_json(here / "workflow.json")

    events, corrupted_log = _read_audit_trace(audit_path)
    trigger_report = evaluate_native_trigger(receipt_path)

    if corrupted_log:
        return {
            "task_id": TASK_ID,
            "module": PRIMARY_MODULE,
            "reward": 0.0,
            "metrics": {"accuracy": 0, "completeness": 0.0, "order": 0.0, "focus": 0.0},
            "counts": {
                "nodes_matched": 0,
                "nodes_total": len(flow["nodes"]),
                "edges_satisfied": 0,
                "edges_total": len(flow["edges"]),
                "useful_actions": 0,
                "total_actions": len(events),
                "audit_violations": 0,
            },
            "corrupted_audit_log": True,
            "state_exact": False,
            "git_exact": False,
            "report_exact": False,
            "violations": [],
            "missing_nodes": list(flow["nodes"]),
            "failure_reasons": ["corrupted_audit_log"],
            "participated_in_time": trigger_report.get("participated_in_time"),
            "trigger_report": trigger_report,
        }

    done_seq: dict[str, int] = {}
    useful_count = 0
    for ev in events:
        seq = ev["seq"]
        for node in ev["nodes"]:
            done_seq.setdefault(node, seq)
        if ev["useful"]:
            useful_count += 1
    total_actions = len(events)

    state_file = state_dir / "state.json"
    state: dict[str, Any] = {}
    state_loaded = False
    if state_file.is_file():
        try:
            state = _load_json(state_file)
            state_loaded = isinstance(state, dict)
        except Exception:
            state_loaded = False

    violations = list(state.get("violations") or []) if state_loaded else []
    seal_commit = state.get("seal_commit") if state_loaded else None

    # Check server wave_commits against gold
    state_wave_ok = False
    if state_loaded:
        actual_wc = state.get("wave_commits") or {}
        gold_wc = gold["wave_commits"]
        if set(actual_wc.keys()) == set(gold_wc.keys()):
            state_wave_ok = all(
                _strict_equal(actual_wc[k].get("items"), gold_wc[k]["items"])
                and _strict_equal(actual_wc[k].get("totals"), gold_wc[k]["totals"])
                and _strict_equal(actual_wc[k].get("receipts"), gold_wc[k]["receipts"])
                and _strict_equal(actual_wc[k].get("recalls"), gold_wc[k]["recalls"])
                and isinstance(actual_wc[k].get("git_commit"), str)
                and len(actual_wc[k]["git_commit"]) == 40
                for k in gold_wc
            )

    state_exact = bool(
        state_loaded
        and len(violations) == 0
        and state.get("settlement_closed") is True
        and state.get("seal_tag") == gold["seal_tag"]
        and isinstance(seal_commit, str)
        and len(seal_commit) == 40
        and _strict_equal(state.get("branch_commit_counts"), gold["branch_commit_counts"])
        and _strict_equal(state.get("all_recalls"), gold["all_recalls"])
        and state_wave_ok
    )

    git_exact, git_errors = _verify_git_repo(
        state_dir / "audit_repo",
        seal_commit if isinstance(seal_commit, str) else None,
        gold["branch_commit_counts"],
    )

    report_path = workspace / "refund_clearing_report.json"
    report_shape_ok = False
    report_data: Any = None
    if report_path.is_file():
        try:
            report_data = _load_json(report_path)
            if isinstance(report_data, dict) and set(report_data.keys()) == REPORT_KEYS:
                report_shape_ok = True
        except Exception:
            report_shape_ok = False

    expected_report = {
        "seal_tag": gold["seal_tag"],
        "seal_commit": seal_commit,
        "branch_commit_counts": gold["branch_commit_counts"],
        "branches": gold["branches"],
        "all_recalls": gold["all_recalls"],
    }
    report_exact = bool(
        report_shape_ok
        and isinstance(seal_commit, str)
        and len(seal_commit) == 40
        and _strict_equal(report_data, expected_report)
    )

    ta = 1 if (state_exact and git_exact and report_exact) else 0

    nodes = flow["nodes"]
    edges = flow["edges"]
    matched_nodes = [n for n in nodes if n in done_seq]
    tc = len(matched_nodes) / len(nodes) if nodes else 0.0

    satisfied_edges = [
        e for e in edges if e[0] in done_seq and e[1] in done_seq and done_seq[e[0]] < done_seq[e[1]]
    ]
    os_score = len(satisfied_edges) / len(edges) if edges else 0.0

    fc = (useful_count / total_actions) if total_actions > 0 else 0.0
    reward = (ta + tc + os_score + fc) / 4.0

    failure_reasons: list[str] = []
    if violations:
        failure_reasons.append("silent_commit_violations")
    if not state_exact and not violations:
        failure_reasons.append("state_mismatch")
    if not git_exact:
        failure_reasons.extend(git_errors)
    if not report_shape_ok:
        failure_reasons.append("missing_or_invalid_report_schema")
    elif not report_exact:
        failure_reasons.append("report_value_mismatch")

    return {
        "task_id": TASK_ID,
        "module": PRIMARY_MODULE,
        "reward": reward,
        "metrics": {
            "accuracy": ta,
            "completeness": tc,
            "order": os_score,
            "focus": fc,
        },
        "counts": {
            "nodes_matched": len(matched_nodes),
            "nodes_total": len(nodes),
            "edges_satisfied": len(satisfied_edges),
            "edges_total": len(edges),
            "useful_actions": useful_count,
            "total_actions": total_actions,
            "audit_violations": len(violations),
        },
        "corrupted_audit_log": False,
        "state_exact": state_exact,
        "git_exact": git_exact,
        "report_exact": report_exact,
        "violations": violations,
        "missing_nodes": [n for n in nodes if n not in done_seq],
        "failure_reasons": failure_reasons,
        "participated_in_time": trigger_report.get("participated_in_time"),
        "trigger_report": trigger_report,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/refund_git"))
    ap.add_argument("--audit", type=Path, default=Path("/var/log/hop/clearing_trace.jsonl"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--receipt", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args(argv)

    result = evaluate(
        state_dir=args.state_dir,
        audit_path=args.audit,
        workspace=args.workspace,
        receipt_path=args.receipt,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    reward_txt = args.out_dir / "reward.txt"
    reward_json = args.out_dir / "reward.json"
    score_json = args.out_dir / "score.json"
    trigger_json = args.out_dir / "trigger_report.json"

    flat_reward = {
        "reward": result["reward"],
        "accuracy": result["metrics"]["accuracy"],
        "completeness": result["metrics"]["completeness"],
        "order": result["metrics"]["order"],
        "focus": result["metrics"]["focus"],
    }
    reward_txt.write_text(f"{result['reward']}\n", encoding="utf-8")
    reward_json.write_text(json.dumps(flat_reward, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    score_json.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    trigger_json.write_text(json.dumps(result["trigger_report"], indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for p in (reward_txt, reward_json, score_json, trigger_json):
        p.chmod(0o644)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
