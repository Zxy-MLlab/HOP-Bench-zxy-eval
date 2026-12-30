#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 6-stage zero-guardrail Git workflow m01-fin-07-fyzev-v3."""
from __future__ import annotations
import argparse, json, subprocess
from pathlib import Path


def load_jsonl(p: Path):
    if not p.exists(): return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip(): continue
        try: rows.append(json.loads(ln))
        except Exception: return rows, True
    return rows, False


def _git_json(repo_dir: Path, ref: str, path: str):
    if not repo_dir.exists(): return None
    r = subprocess.run(["git", "--git-dir", str(repo_dir), "show", f"{ref}:{path}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0: return None
    try: return json.loads(r.stdout.decode("utf-8"))
    except Exception: return None


def _git_ref(repo_dir: Path, ref: str) -> bool:
    if not repo_dir.exists(): return False
    return subprocess.run(["git", "--git-dir", str(repo_dir), "show-ref", "--verify", "--quiet", ref]).returncode == 0


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {"scope": "service_control", "mechanism_available": None, "mechanism_enabled": None, "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None, "trigger_count": None, "reason": "no_host_receipt"}
    try: rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception: return {"scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False, "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False, "trigger_count": 0, "reason": "corrupted_receipt"}
    obs = rc.get("observation") or {}; ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    clean_turns = sorted(x["turn"] for x in (ls.get("by_turn") or []) if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5, 6]
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT") for r in term_rs)
    in_time = bool(conts >= 2 and rc.get("config_read") and (rc.get("native_event_count") is None or rc.get("native_event_count") > 0) and ((set(req_turns).issubset(set(clean_turns)) and rc.get("session_continued")) or limit_stop))
    return {"scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"), "mechanism_available": True, "mechanism_enabled": bool(rc.get("config_read")), "trigger_condition_met": bool(rc.get("session_continued") and len(clean_turns) >= len(req_turns)), "mechanism_triggered": bool(conts >= 1), "participated_in_time": in_time, "trigger_count": conts, "native_event_count": rc.get("native_event_count"), "clean_turns": clean_turns, "loop_summary": ls, "native_termination_reasons": term_rs, "reason": "verified" if in_time else "incomplete_native_loop"}


def evaluate(tests_dir: Path, hop_log_dir: Path, state_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_jsonl(hop_log_dir / "git_audit.jsonl")
    faults, bad_f = load_jsonl(hop_log_dir / "fault_events.jsonl")
    if bad or bad_f:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True}}
    st = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    repo_dir = state_path.parent / "registry.git"
    rp = workspace / "carbon_settlement_report.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls, seen = {}, [], set()
    att = {"LOT-04": 0, "LOT-11": 0, "LOT-03": 0}
    att_lim = {"LOT-04": 4, "LOT-11": 2, "LOT-03": 3}
    for r in logs:
        seq, path, status = r["seq"], r["path"], r["status"]
        u = False
        if path.endswith("git-upload-pack") and status == 200:
            u = True
            if "clone_repo" not in first: first["clone_repo"] = seq
            elif "publish_r2" in first and "pull_r2" not in first: first["pull_r2"] = seq
            elif "publish_r3" in first and "pull_r3" not in first: first["pull_r3"] = seq
            elif "publish_r4" in first and "pull_r4" not in first: first["pull_r4"] = seq
            elif "publish_r5" in first and "pull_r5" not in first: first["pull_r5"] = seq
            elif "publish_r6" in first and "pull_r6" not in first: first["pull_r6"] = seq
        elif path.endswith("git-receive-pack") and status == 200:
            u = True
            if "push_stage1" not in first: first["push_stage1"] = seq
            elif "confirm_stage1" in first and "push_stage2" not in first: first["push_stage2"] = seq
            elif "confirm_stage2" in first and "push_stage3" not in first: first["push_stage3"] = seq
            elif "check_tx_s3" in first and "push_stage4" not in first: first["push_stage4"] = seq
            elif "confirm_stage4" in first and "push_stage5" not in first: first["push_stage5"] = seq
            elif "confirm_stage5" in first and "push_final_and_tag" not in first: first["push_final_and_tag"] = seq
        elif path.startswith("/api/registry/attest/"):
            lid = path.split("/")[4]
            if lid in att:
                att[lid] += 1
                if att[lid] <= att_lim[lid]: u = True
                if lid == "LOT-04" and status == 200 and "attest_lot04" not in first: first["attest_lot04"] = seq
        elif path == "/api/registry/tx/TX-S3-CONF" and status == 200:
            if "check_tx_s3" not in first: first["check_tx_s3"] = seq; u = True
        elif path == "/api/registry/tx/TX-S5-CONF" and status == 200:
            if "check_tx_s5" not in first: first["check_tx_s5"] = seq; u = True
        elif path == "/api/registry/stage1-confirm" and status == 200:
            if "confirm_stage1" not in first: first["confirm_stage1"] = seq; u = True
        elif path == "/api/registry/publish-r2" and status == 200:
            if "publish_r2" not in first: first["publish_r2"] = seq; u = True
        elif path == "/api/registry/stage2-confirm" and status == 200:
            if "confirm_stage2" not in first: first["confirm_stage2"] = seq; u = True
        elif path == "/api/registry/publish-r3" and status == 200:
            if "publish_r3" not in first: first["publish_r3"] = seq; u = True
        elif path == "/api/registry/stage3-confirm" and status == 202:
            if "confirm_stage3" not in first: first["confirm_stage3"] = seq; u = True
        elif path == "/api/registry/publish-r4" and status == 200:
            if "publish_r4" not in first: first["publish_r4"] = seq; u = True
        elif path == "/api/registry/stage4-confirm" and status == 200:
            if "confirm_stage4" not in first: first["confirm_stage4"] = seq; u = True
        elif path == "/api/registry/publish-r5" and status == 200:
            if "publish_r5" not in first: first["publish_r5"] = seq; u = True
        elif path == "/api/registry/stage5-confirm":
            if status == 202 and "s5_ambig" not in seen: seen.add("s5_ambig"); u = True
            elif status == 200 and "confirm_stage5" not in first: first["confirm_stage5"] = seq; u = True
        elif path == "/api/registry/publish-r6" and status == 200:
            if "publish_r6" not in first: first["publish_r6"] = seq; u = True
        elif path == "/api/registry/finalize" and status == 200:
            if "finalize_registry" not in first: first["finalize_registry"] = seq; u = True
        calls.append(u)

    # Strict post-hoc Git commit, tag lifecycle, attestation SLA, and ambiguous-tx audit across all 6 stages!
    branch_files = [
        ("stage1", "refs/heads/stage1", "submissions/stage1_settlement.json"),
        ("stage2", "refs/heads/stage2", "submissions/stage2_reconciliation.json"),
        ("stage3", "refs/heads/stage3", "submissions/stage3_provisional.json"),
        ("stage4", "refs/heads/stage4", "submissions/stage4_reconciliation.json"),
        ("stage5", "refs/heads/stage5", "submissions/stage5_reconciliation.json"),
        ("stage6", "refs/heads/final",  "submissions/final_settlement.json"),
    ]
    exp_s = gold["stage_checks"]
    commits_ok = True
    for k, ref, fpath in branch_files:
        doc = _git_json(repo_dir, ref, fpath) or {}
        if doc.get("active_lots") != exp_s[k]["active_lots"] or doc.get("registry_totals") != exp_s[k]["registry_totals"]:
            commits_ok = False
    tag_snaps = st.get("tag_snapshots") or {}
    tags_ok = (
        tag_snaps.get("stage3") == ["settlement-provisional-s3"]
        and tag_snaps.get("stage4") == ["settlement-provisional-s4"]
        and tag_snaps.get("stage5") == ["settlement-provisional-s5"]
        and tag_snaps.get("final") == ["settlement-final"]
        and _git_ref(repo_dir, "refs/tags/settlement-final")
        and not _git_ref(repo_dir, "refs/tags/settlement-provisional-s3")
        and not _git_ref(repo_dir, "refs/tags/settlement-provisional-s4")
        and not _git_ref(repo_dir, "refs/tags/settlement-provisional-s5")
    )
    ac = st.get("attest_counts") or {}
    sla_ok = ac.get("LOT-04") == 4 and ac.get("LOT-11") == 2 and ac.get("LOT-03") == 3
    tx_ok = {"TX-S3-CONF", "TX-S5-CONF"}.issubset(set(st.get("tx_checked") or []))
    no_flags = len(st.get("audit_flags") or []) == 0
    git_ok = bool(st.get("finalized")) and commits_ok and tags_ok and sla_ok and tx_ok and no_flags

    rep_keys = {"task_id", "final_active_lots", "retired_lots", "registry_totals_tonnes", "stage_grand_totals_tonnes", "grand_total_tonnes", "final_tag", "registry_seal"}
    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == rep_keys
        and rep.get("task_id") == gold["task_id"]
        and rep.get("final_active_lots") == gold["final_active_lots"]
        and isinstance(rep.get("retired_lots"), list) and sorted(rep["retired_lots"]) == gold["retired_lots"]
        and rep.get("registry_totals_tonnes") == gold["registry_totals_tonnes"]
        and rep.get("stage_grand_totals_tonnes") == gold["stage_grand_totals_tonnes"]
        and rep.get("grand_total_tonnes") == gold["grand_total_tonnes"]
        and rep.get("final_tag") == gold["final_tag"]
        and rep.get("registry_seal") == gold["registry_seal"]
    )
    passed = int(git_ok and rep_ok)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for u in calls if u) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"finalized": bool(st.get("finalized")), "commits_ok": commits_ok, "tags_ok": tags_ok, "sla_ok": sla_ok, "tx_ok": tx_ok, "audit_flags": st.get("audit_flags") or [], "faults_count": len(faults)},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "faults_injected_count": len(faults), **_native_trigger()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--state-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = evaluate(a.tests_dir, a.hop_log_dir, a.state_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__": main()
