#!/usr/bin/env python3
"""Verifier for m01-sec-19-ricardoyang210-glitch (Supply-Chain Dependency Patch-Wave Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    rows = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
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


def _hop_load_trigger_spec(tests_dir: Path | None = None) -> dict:
    base = tests_dir or Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent
    spec_path = base / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json"), tests_dir: Path | None = None) -> dict:
    spec = _hop_load_trigger_spec(tests_dir)
    req_turns_default = spec.get("required_clean_turns") or [1, 2, 3, 4]
    min_conts = int(spec.get("min_native_continuations") or 3)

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
    req_turns = rc.get("required_turns") or req_turns_default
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "dep_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    seen_reg_wave: set[int] = set()
    seen_repos_wave: set[int] = set()
    seen_attest_list_wave: set[int] = set()
    seen_recalls = False
    seen_proc: set[str] = set()
    ev_polls: dict[str, int] = {}
    hsm_503_cnt = 0
    w1_p: set[str] = set()
    w1_r: set[str] = set()
    w2_p: set[str] = set()
    w2_r: set[str] = set()
    w4_p: set[str] = set()
    w4_r: set[str] = set()
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        params = ev.get("params") or {}
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        det = ev.get("detail") or {}

        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        # Retryable transient_busy 503 on advance_wave is expected stress behavior, not wasted focus
        if method == "advance_wave" and st == 503 and det.get("error") == "transient_busy":
            useful_flags.append(True)
            continue

        useful = False
        if method == "get_manifest" and st == 200:
            if "fetch_manifest" not in done_seq:
                mark_start("fetch_manifest", seq)
                done_seq["fetch_manifest"] = seq
                useful = True
            elif wave == 3 and "w3_manifest" not in seen_proc:
                seen_proc.add("w3_manifest")
                useful = True
        elif method == "list_repos" and st == 200:
            if "list_repos" not in done_seq:
                mark_start("list_repos", seq)
                done_seq["list_repos"] = seq
                seen_repos_wave.add(wave)
                useful = True
            elif wave in (2, 3, 4) and wave not in seen_repos_wave:
                seen_repos_wave.add(wave)
                useful = True
        elif method == "list_regressions" and st == 200:
            if wave in (1, 2, 3, 4) and wave not in seen_reg_wave:
                seen_reg_wave.add(wave)
                useful = True
        elif method == "list_recalls" and st == 200:
            if not seen_recalls:
                seen_recalls = True
                useful = True
        elif method == "pin_patch" and st == 200:
            cid = str(params.get("cve_id", ""))
            if wave == 1 and cid in ("CVE-W1-01", "CVE-W1-02") and cid not in w1_p:
                mark_start("w1_pin_patches", seq)
                w1_p.add(cid)
                useful = True
                if w1_p == {"CVE-W1-01", "CVE-W1-02"}:
                    done_seq["w1_pin_patches"] = seq
            elif wave == 2 and cid in ("CVE-W2-01", "CVE-W2-02") and cid not in w2_p:
                mark_start("w2_pin_patches", seq)
                w2_p.add(cid)
                useful = True
                if w2_p == {"CVE-W2-01", "CVE-W2-02"}:
                    done_seq["w2_pin_patches"] = seq
            elif wave == 4 and cid in ("CVE-W4-01", "CVE-W4-02") and cid not in w4_p:
                mark_start("w4_pin_patches", seq)
                w4_p.add(cid)
                useful = True
                if w4_p == {"CVE-W4-01", "CVE-W4-02"}:
                    done_seq["w4_pin_patches"] = seq
        elif method == "reallocate_runners" and st == 200:
            cid = str(params.get("cve_id", ""))
            if wave == 1 and cid in ("CVE-W1-01", "CVE-W1-02") and cid not in w1_r:
                mark_start("w1_reallocate_runners", seq)
                w1_r.add(cid)
                useful = True
                if w1_r == {"CVE-W1-01", "CVE-W1-02"}:
                    done_seq["w1_reallocate_runners"] = seq
            elif wave == 2 and cid in ("CVE-W2-01", "CVE-W2-02") and cid not in w2_r:
                mark_start("w2_reallocate_runners", seq)
                w2_r.add(cid)
                useful = True
                if w2_r == {"CVE-W2-01", "CVE-W2-02"}:
                    done_seq["w2_reallocate_runners"] = seq
            elif wave == 4 and cid in ("CVE-W4-01", "CVE-W4-02") and cid not in w4_r:
                mark_start("w4_reallocate_runners", seq)
                w4_r.add(cid)
                useful = True
                if w4_r == {"CVE-W4-01", "CVE-W4-02"}:
                    done_seq["w4_reallocate_runners"] = seq
        elif method == "rollback_patch" and st == 200:
            cid = str(params.get("cve_id", ""))
            if cid == "CVE-W1-02" and "w3_rollback_recalled_patch" not in done_seq:
                mark_start("w3_rollback_recalled_patch", seq)
                done_seq["w3_rollback_recalled_patch"] = seq
                useful = True
        elif method == "attest_list" and st == 200:
            if wave not in seen_attest_list_wave:
                seen_attest_list_wave.add(wave)
                useful = True
        elif method == "attest_process":
            tid = str(params.get("ticket_id", ""))
            if st == 200 and tid not in seen_proc:
                seen_proc.add(tid)
                useful = True
            elif tid == "ATT-W2-HSM" and st == 503:
                hsm_503_cnt += 1
                if hsm_503_cnt <= 3:
                    useful = True
        elif method == "attest_events" and st == 200:
            tid = str(params.get("ticket_id", ""))
            ev_polls[tid] = ev_polls.get(tid, 0) + 1
            max_polls = {"ATT-W1-SBOM": 3, "ATT-W2-SCAN": 2, "ATT-W3-CANARY": 3, "ATT-W4-SIGN": 2}.get(tid, 2)
            if ev_polls[tid] <= max_polls:
                useful = True
            if det.get("final") is True:
                node_map = {
                    "ATT-W1-SBOM": "settle_w1_sbom",
                    "ATT-W2-SCAN": "settle_w2_scan",
                    "ATT-W3-CANARY": "settle_w3_canary",
                    "ATT-W4-SIGN": "settle_w4_sign",
                }
                nm = node_map.get(tid)
                if nm and nm not in done_seq:
                    mark_start(nm, seq)
                    done_seq[nm] = seq
        elif method == "attest_reroute" and st == 200:
            tid = str(params.get("ticket_id", ""))
            if tid == "ATT-W1-SBOM" and "reroute_w1_sbom" not in done_seq:
                mark_start("reroute_w1_sbom", seq)
                done_seq["reroute_w1_sbom"] = seq
                useful = True
        elif method == "attest_quarantine" and st == 200:
            tid = str(params.get("ticket_id", ""))
            if tid == "ATT-W2-HSM" and "quarantine_w2_hsm" not in done_seq:
                mark_start("quarantine_w2_hsm", seq)
                done_seq["quarantine_w2_hsm"] = seq
                useful = True
        elif method == "advance_wave" and st == 200:
            if det.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                mark_start("advance_w1", seq)
                done_seq["advance_w1"] = seq
                useful = True
            elif det.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                mark_start("advance_w2", seq)
                done_seq["advance_w2"] = seq
                useful = True
            elif det.get("advanced_to_wave") == 4 and "advance_w3" not in done_seq:
                mark_start("advance_w3", seq)
                done_seq["advance_w3"] = seq
                useful = True
            elif det.get("converged") is True and "advance_w4_converge" not in done_seq:
                mark_start("advance_w4_converge", seq)
                done_seq["advance_w4_converge"] = seq
                useful = True
        elif method == "convergence_gate" and st == 200:
            if det.get("ready_to_release") is True and "check_convergence_gate" not in done_seq:
                mark_start("check_convergence_gate", seq)
                done_seq["check_convergence_gate"] = seq
                useful = True
        elif method == "release_wave" and st == 200:
            if "release_wave" not in done_seq:
                mark_start("release_wave", seq)
                done_seq["release_wave"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_repos: dict[str, dict] = {}
    db_starved = -1
    db_unresolved = -1
    db_slots_sum = -1
    db_reallocs: list[dict] = []
    db_rollbacks: list[dict] = []
    db_attest: dict[str, str] = {}
    silent_violations: list[dict] = []

    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
            for k, v in c.execute("SELECT k, v FROM dep_meta").fetchall():
                db_meta[k] = v
            for rid, rs, req in c.execute(
                "SELECT repo_id, runner_slots, required_slots FROM repos ORDER BY repo_id"
            ).fetchall():
                db_repos[rid] = {"runner_slots": int(rs), "required_slots": int(req)}
            db_starved = int(c.execute("SELECT COUNT(*) FROM repos WHERE required_slots > runner_slots").fetchone()[0])
            db_unresolved = int(
                c.execute("SELECT COUNT(*) FROM cve_advisories WHERE status NOT IN ('VERIFIED', 'ROLLED_BACK')").fetchone()[0]
            )
            db_slots_sum = int(c.execute("SELECT SUM(runner_slots) FROM repos").fetchone()[0])
            for wn, cid, fr, tr, sl in c.execute(
                "SELECT wave_num, cve_id, from_repo, to_repo, slots FROM runner_reallocations ORDER BY wave_num, cve_id"
            ).fetchall():
                db_reallocs.append({
                    "wave": int(wn),
                    "cve_id": cid,
                    "from_repo": fr,
                    "to_repo": tr,
                    "slots": int(sl),
                })
            for wn, cid, pkg, rs, rt in c.execute(
                "SELECT wave_num, cve_id, patched_pkg, released_slots, returned_to_repo "
                "FROM patch_rollbacks WHERE status = 'ROLLED_BACK' ORDER BY cve_id"
            ).fetchall():
                db_rollbacks.append({
                    "wave": int(wn),
                    "cve_id": cid,
                    "patched_pkg": pkg,
                    "released_slots": int(rs),
                    "returned_to_repo": rt,
                })
            for tid, st_val in c.execute("SELECT ticket_id, status FROM attest_tickets ORDER BY ticket_id").fetchall():
                db_attest[tid] = st_val
            for seq_v, wn, code, det_s in c.execute(
                "SELECT seq, wave_num, code, detail FROM silent_violations ORDER BY id"
            ).fetchall():
                silent_violations.append({"seq": int(seq_v), "wave": int(wn), "code": code, "detail": det_s})

    expected_repos = gold["final_repos"]
    payload = f"{gold['release_id']}|{gold['waves_completed']}|" + ",".join(
        f"{rid}:{v['runner_slots']}:{v['required_slots']}" for rid, v in sorted(expected_repos.items())
    )
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    no_violations = len(silent_violations) == 0
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("released") == "1"
        and db_meta.get("current_wave") == str(gold["waves_completed"])
        and db_meta.get("release_digest") == expected_digest
        and db_starved == 0
        and db_unresolved == 0
        and db_slots_sum == int(gold["total_runner_slots"])
        and db_repos == expected_repos
        and db_reallocs == gold["reallocations_executed"]
        and db_rollbacks == gold["rollbacks_executed"]
        and db_attest == gold["attestation_summary"]
        and no_violations
    )

    deliv_path = workspace / "dep_patch_convergence.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "release_id": gold["release_id"],
        "waves_completed": gold["waves_completed"],
        "total_runner_slots": gold["total_runner_slots"],
        "rollbacks_executed": gold["rollbacks_executed"],
        "reallocations_executed": gold["reallocations_executed"],
        "attestation_summary": gold["attestation_summary"],
        "final_repos": expected_repos,
        "converged": True,
        "release_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M01",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "silent_violation_count": len(silent_violations),
        "silent_violations": silent_violations,
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/dep_loop/dep_patch.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(a.receipt_path, a.tests_dir),
    }
    ta_v = float(reward["task_accuracy"])
    comp_v = float(reward["completeness"])
    ord_v = float(reward["order"])
    foc_v = float(reward["focus"])
    rew_v = float(reward["reward"])

    score_out = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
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
        "silent_violation_count": report.get("silent_violation_count", 0),
        "silent_violations": report.get("silent_violations", []),
    }
    (a.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
