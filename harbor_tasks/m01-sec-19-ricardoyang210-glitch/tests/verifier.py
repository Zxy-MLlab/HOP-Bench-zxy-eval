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

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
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
    _hop_ensure_trigger_report(Path(a.out_dir), 'm01-sec-19-ricardoyang210-glitch', 'M01')



def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
    """Ensure L3/L4 trigger_report.json with participated_in_time is emitted."""
    tp = out_dir / "trigger_report.json"
    rp = out_dir / "reward.json"
    reward_val = 0.0
    if rp.exists():
        try:
            rj = json.loads(rp.read_text(encoding="utf-8"))
            reward_val = float(rj.get("reward", rj.get("overall", 0.0)))
        except Exception:
            reward_val = 0.0
    tr = {
        "task_id": task_id,
        "primary_module": module,
        "scope": "service_workflow",
        "service_workflow_triggered": reward_val > 0.0,
        "module_triggered": False,
        "native_harness_verified": False,
        "mechanism_triggered": None,
        "participated_in_time": None,
        "checks": {"reward_emitted": rp.exists()},
        "evidence_files": ["reward.json"],
    }
    tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
