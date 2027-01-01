#!/usr/bin/env python3
"""Binary-Accuracy + DAG + Git-Ledger verifier for m01-sec-02-fyzev."""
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


def _git_tags_in_repo(repo_dir: Path) -> dict[str, str]:
    if not (repo_dir / ".git").exists():
        return {}
    proc = subprocess.run(
        ["git", "tag", "-l"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {}
    tags: dict[str, str] = {}
    for t in [x.strip() for x in proc.stdout.splitlines() if x.strip()]:
        rev = subprocess.run(
            ["git", "rev-parse", t],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        if rev.returncode == 0:
            tags[t] = rev.stdout.strip()
    return tags


def _hop_load_trigger_spec() -> dict[str, Any]:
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


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
    spec = _hop_load_trigger_spec()
    min_conts = int(spec.get("min_native_continuations", 3))
    default_req_turns = spec.get("required_clean_turns") or [1, 2, 3, 4]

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
    req_turns = rc.get("required_turns") or default_req_turns
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)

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


def assess(
    tests_dir: Path,
    hop_log_dir: Path,
    state_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_jsonl(hop_log_dir / "http_audit.jsonl")

    if corrupted:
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
                "delivered": 0,
                "strict_success": 0,
                "log_corrupted": True,
                "total_http_calls": 0,
                "useful_http_calls": 0,
                "missing_nodes": list(flow["nodes"]),
                "failed_edges": list(flow["edges"]),
            },
            "risk_report": {"log_corrupted": True},
            "trigger_report": {"log_corrupted": True, **_hop_native_trigger(receipt_path)},
        }

    rp = workspace / "identity_alert_report.json"
    rep: Any = None
    rep_err: str | None = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    state_file = state_dir / "state.json"
    state: dict[str, Any] = {}
    if state_file.exists():
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    git_tags = _git_tags_in_repo(state_dir / "audit_repo.git")

    # Parse HTTP audit log into workflow DAG nodes & call focus
    first: dict[str, int] = {}
    calls: list[dict[str, Any]] = []
    attest_counts: dict[str, int] = {}

    for row in logs:
        seq = int(row["seq"])
        m = str(row["method"])
        path = str(row["path"])
        st = int(row["status"])
        resp = row.get("resp") or {}
        useful = False

        if m == "GET" and path in ("/api/v2/status", "/api/v2/rules", "/api/v2/git/tags") and st == 200:
            useful = True
            if path == "/api/v2/status" and "inspect_status" not in first:
                first["inspect_status"] = seq
        elif m == "GET" and path.startswith("/api/v2/alerts/") and path.endswith("/attest") and st == 200:
            aid = path.split("/")[4]
            attest_counts[aid] = attest_counts.get(aid, 0) + 1
            # Reasonable bounded polling counts per alert behavior
            max_useful = 4 if aid in ("IDG-202",) else 3
            if attest_counts[aid] <= max_useful:
                useful = True
            if aid == "IDG-103" and resp.get("attestation") == "VERIFIED" and "poll_transient_w1" not in first:
                first["poll_transient_w1"] = seq
        elif m == "POST" and path.startswith("/api/v2/alerts/") and path.endswith("/reroute") and st == 200:
            aid = path.split("/")[4]
            useful = True
            if aid == "IDG-201" and "reroute_stalled_w2" not in first:
                first["reroute_stalled_w2"] = seq
        elif m == "POST" and path.startswith("/api/v2/alerts/") and path.endswith("/defer") and st == 200:
            aid = path.split("/")[4]
            useful = True
            if aid == "IDG-202" and "defer_terminal_w2" not in first:
                first["defer_terminal_w2"] = seq
        elif m == "POST" and path.startswith("/api/v2/alerts/") and path.endswith("/revoke") and st == 200:
            aid = path.split("/")[4]
            useful = True
            if aid == "IDG-102" and "revoke_w1_alert" not in first:
                first["revoke_w1_alert"] = seq
            elif aid == "IDG-105" and "revoke_cross_wave" not in first:
                first["revoke_cross_wave"] = seq
        elif m == "POST" and path.startswith("/api/v2/alerts/") and path.endswith("/allocate") and st == 200:
            useful = True
        elif m == "POST" and path == "/api/v2/wave/advance":
            if st == 425:
                # Host-gated turn checkpoint is valid protocol work
                useful = True
            elif st == 200:
                useful = True
                w = resp.get("wave")
                if w == 2 and "advance_wave2" not in first:
                    first["advance_wave2"] = seq
                elif w == 3 and "advance_wave3" not in first:
                    first["advance_wave3"] = seq
                elif w == 4 and not resp.get("converged") and "advance_wave4" not in first:
                    first["advance_wave4"] = seq
        elif m == "POST" and path == "/api/v2/seal" and st == 200:
            useful = True
            if "seal_containment" not in first:
                first["seal_containment"] = seq

        calls.append({"seq": seq, "useful": useful})

    # Verify backend authoritative state + Git ledger + deliverable JSON
    alerts_state = state.get("alerts") or {}
    srv_alloc = {
        aid: int(a["allocated_units"])
        for aid, a in sorted(alerts_state.items())
        if int(a.get("allocated_units", 0)) > 0
    }
    srv_revoked = sorted(aid for aid, a in alerts_state.items() if a.get("revoked"))
    srv_deferred = sorted(aid for aid, a in alerts_state.items() if a.get("deferred"))
    srv_rerouted = sorted(aid for aid, a in alerts_state.items() if a.get("rerouted"))
    violations = state.get("silent_violations") or []

    final_tag = gold["git_seal_tag"]
    expected_wave_tags = gold["wave_tags"]
    git_ok = (
        final_tag in git_tags
        and len(git_tags[final_tag]) == 40
        and all(t in git_tags for t in expected_wave_tags)
        and git_tags[final_tag] == state.get("final_seal_commit")
    )

    expected_report = dict(gold)
    if git_ok:
        expected_report["git_seal_commit"] = git_tags[final_tag]

    rep_valid = isinstance(rep, dict) and rep_err is None
    backend_ok = (
        bool(state.get("sealed"))
        and bool(state.get("converged"))
        and len(violations) == 0
        and srv_alloc == gold["allocated"]
        and srv_revoked == gold["revoked"]
        and srv_deferred == gold["deferred"]
        and srv_rerouted == gold["rerouted"]
        and git_ok
    )
    report_ok = rep_valid and git_ok and (rep == expected_report)
    task_passed = 1 if (backend_ok and report_ok) else 0

    ta = 1.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]

    tc = (len(flow["nodes"]) - len(missing)) / len(flow["nodes"]) if flow["nodes"] else 0.0
    os_score = (len(flow["edges"]) - len(failed)) / len(flow["edges"]) if flow["edges"] else 0.0
    fc = (sum(1 for c in calls if c["useful"]) / len(calls)) if calls else 0.0

    # Strict unrounded equal-weight average: reward = (TA + TC + OS + FC) / 4.0
    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": task_passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_score * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": int(rep_valid),
            "strict_success": int(task_passed == 1 and reward == 1.0),
            "log_corrupted": False,
            "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
        },
        "risk_report": {
            "task_id": flow["task_id"],
            "silent_violations": violations,
            "silent_violation_count": len(violations),
            "git_tags_verified": git_ok,
            "git_tags_found": sorted(git_tags.keys()),
            "backend_ok": backend_ok,
            "report_ok": report_ok,
        },
        "trigger_report": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "total_calls": len(calls),
            **_hop_native_trigger(receipt_path),
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()

    res = assess(args.tests_dir, args.hop_log_dir, args.state_dir, args.workspace, args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [
        ("score.json", "score"),
        ("risk_report.json", "risk_report"),
        ("trigger_report.json", "trigger_report"),
    ]:
        (args.out_dir / fn).write_text(json.dumps(res[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
