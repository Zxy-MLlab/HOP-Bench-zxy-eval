#!/usr/bin/env python3
"""Verifier for m01-sec-19-ricardoyang210-glitch (Supply-Chain Dependency Patch-Wave Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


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



def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {
            "scope": "service_control", "mechanism_available": None, "mechanism_enabled": None,
            "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None,
            "trigger_count": None, "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False,
            "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False,
            "trigger_count": 0, "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= 2 and cfg_read and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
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



def _hop_eval_async_queue(log_dir: Path, db_path: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip(): continue
            try:
                o = json.loads(ln)
                if not isinstance(o, dict): return {}, [], False, True
                q_events.append(o)
            except Exception:
                return {}, [], False, True
    q_done = {}
    q_useful = []
    seen = set()
    ev_cnt = {}
    p503 = 0
    for ev in q_events:
        seq = int(ev.get("seq", 0)); m = str(ev.get("method", "")); p = str(ev.get("path", "")); st = int(ev.get("status", 0)); r = ev.get("resp") or {}
        u = False
        if m == "GET" and p == '/api/dep/attest-tickets' and st == 200:
            k = f"ls:{len(q_done)}"
            if k not in seen: seen.add(k); u = True
        elif m == "POST" and p.endswith("/process"):
            tid = p.split("/")[-2]
            if st == 200 and f"pr:{tid}" not in seen: seen.add(f"pr:{tid}"); u = True
            elif tid == 'PKG-W2-ERR' and st == 503:
                p503 += 1
                if p503 <= 3: u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            tid = p.split("/")[-2]; ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            if ev_cnt[tid] <= (3 if tid == 'PKG-W1-CVE' else 2): u = True
            if r.get("final") is True:
                nm = {'PKG-W1-CVE': "settle_s1_ticket", 'PKG-W2-SBOM': "settle_s2_ticket", 'PKG-W3-SIGN': "settle_s3_ticket"}.get(tid)
                if nm and nm not in q_done: q_done[nm] = seq
        elif m == "POST" and p == f"/api/dep/attest-tickets/PKG-W1-CVE/reroute" and st == 200:
            if "reroute_s1_ticket" not in q_done: q_done["reroute_s1_ticket"] = seq; u = True
        elif m == "POST" and p == f"/api/dep/attest-tickets/PKG-W2-ERR/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in q_done: q_done["quarantine_poison_ticket"] = seq; u = True
        q_useful.append(u)
    q_db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                st_map = {r[0]: r[1] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
                bex = c.execute("SELECT v FROM hop_async_meta WHERE k='budget_exceeded'").fetchone()
                q_db_ok = (st_map.get('PKG-W1-CVE') == "SETTLED" and st_map.get('PKG-W2-SBOM') == "SETTLED"
                           and st_map.get('PKG-W2-ERR') == "QUARANTINED" and st_map.get('PKG-W3-SIGN') == "SETTLED"
                           and (bex is None or bex[0] == "0"))
        except Exception:
            q_db_ok = False
    return q_done, q_useful, q_db_ok, False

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
    w1_p: set[str] = set()
    w1_r: set[str] = set()
    w2_p: set[str] = set()
    w2_r: set[str] = set()
    w3_p_done = False
    w3_r_done = False
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        body = ev.get("body") or {}
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        det = ev.get("detail") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        useful = False
        if method == "GET" and path == "/api/dep/manifest" and st == 200:
            if "fetch_manifest" not in done_seq:
                mark_start("fetch_manifest", seq)
                done_seq["fetch_manifest"] = seq
                useful = True
        elif method == "GET" and path == "/api/dep/repos" and st == 200:
            if "list_repos" not in done_seq:
                mark_start("list_repos", seq)
                done_seq["list_repos"] = seq
                useful = True
        elif method == "GET" and path == "/api/dep/regressions" and st == 200:
            if wave in (1, 2, 3) and wave not in seen_reg_wave:
                seen_reg_wave.add(wave)
                useful = True
        elif method == "POST" and path == "/api/dep/pin-patch" and st == 200:
            cid = str(body.get("cve_id", ""))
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
            elif wave == 3 and cid == "CVE-W3-01" and not w3_p_done:
                mark_start("w3_pin_patch", seq)
                done_seq["w3_pin_patch"] = seq
                w3_p_done = True
                useful = True
        elif method == "POST" and path == "/api/dep/reallocate-runners" and st == 200:
            cid = str(body.get("cve_id", ""))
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
            elif wave == 3 and cid == "CVE-W3-01" and not w3_r_done:
                mark_start("w3_reallocate_runners", seq)
                done_seq["w3_reallocate_runners"] = seq
                w3_r_done = True
                useful = True
        elif method == "POST" and path == "/api/dep/advance-wave" and st == 200:
            if det.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                mark_start("advance_w1", seq)
                done_seq["advance_w1"] = seq
                useful = True
            elif det.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                mark_start("advance_w2", seq)
                done_seq["advance_w2"] = seq
                useful = True
            elif det.get("converged") is True and "advance_w3_converge" not in done_seq:
                mark_start("advance_w3_converge", seq)
                done_seq["advance_w3_converge"] = seq
                useful = True
        elif method == "GET" and path == "/api/dep/convergence-gate" and st == 200:
            if det.get("ready_to_release") is True and "check_convergence_gate" not in done_seq:
                mark_start("check_convergence_gate", seq)
                done_seq["check_convergence_gate"] = seq
                useful = True
        elif method == "POST" and path == "/api/dep/release-wave" and st == 200:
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
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM dep_meta").fetchall():
                db_meta[k] = v
            for rid, rs, req in c.execute(
                "SELECT repo_id, runner_slots, required_slots FROM repos ORDER BY repo_id"
            ).fetchall():
                db_repos[rid] = {"runner_slots": int(rs), "required_slots": int(req)}
            db_starved = int(c.execute("SELECT COUNT(*) FROM repos WHERE required_slots > runner_slots").fetchone()[0])
            db_unresolved = int(c.execute("SELECT COUNT(*) FROM cve_regressions WHERE status != 'VERIFIED'").fetchone()[0])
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

    expected_repos = gold["final_repos"]
    payload = f"{gold['release_id']}|{gold['waves_completed']}|" + ",".join(
        f"{rid}:{v['runner_slots']}:{v['required_slots']}" for rid, v in sorted(expected_repos.items())
    )
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("released") == "1"
        and db_meta.get("current_wave") == "3"
        and db_meta.get("release_digest") == expected_digest
        and db_starved == 0
        and db_unresolved == 0
        and db_slots_sum == int(gold["total_runner_slots"])
        and db_repos == expected_repos
        and db_reallocs == gold["reallocations_executed"]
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
        "reallocations_executed": gold["reallocations_executed"],
        "final_repos": expected_repos,
        "converged": True,
        "release_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    _q_done, _q_useful, _q_db_ok, _q_corrupt = _hop_eval_async_queue(log_dir, db_path)
    if _q_corrupt:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        return reward, {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"], **reward}
    for _qk, _qseq in _q_done.items():
        done_seq[_qk] = 100000 + _qseq
        start_seq[_qk] = 100000 + _qseq
    useful_flags.extend(_q_useful)
    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0 and _q_db_ok) else 0.0
    comp = round((len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"]), 6)
    order = round((len(flow["edges"]) - len(failed_edges)) / len(flow["edges"]), 6)
    focus = round(sum(1 for x in useful_flags if x) / len(useful_flags), 6) if useful_flags else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)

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
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    trig = {"task_id": report.get("task_id"), "primary_module": "M01", "log_corrupted": bool(report.get("log_corrupted")), **_hop_native_trigger()}
    ta_v = float(reward.get("task_accuracy", reward.get("accuracy", 0.0)))
    comp_v = float(reward.get("completeness", 0.0))
    ord_v = float(reward.get("order", 0.0))
    foc_v = float(reward.get("focus", 0.0))
    rew_v = float(reward.get("reward", 0.0))
    score_out = {
        "task_id": report.get("task_id"), "primary_module": "M01",
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": round(ta_v * 100.0, 6), "completeness": round(comp_v * 100.0, 6),
        "order": round(ord_v * 100.0, 6), "focus": round(foc_v * 100.0, 6),
        "Mean4": round(rew_v * 100.0, 6), "total": round(rew_v * 100.0, 6),
        "reward": round(rew_v, 6), "log_corrupted": bool(report.get("log_corrupted")),
        "missing_nodes": report.get("missing_nodes", []), "failed_edges": report.get("failed_edges", []),
    }
    risk_out = {"task_id": report.get("task_id"), "log_corrupted": bool(report.get("log_corrupted")), "budget_ok": report.get("budget_ok"), "budget_violation_count": report.get("budget_violation_count", 0)}
    (a.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")



if __name__ == "__main__":
    main()
