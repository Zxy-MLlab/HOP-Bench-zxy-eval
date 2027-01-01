#!/usr/bin/env python3
"""Verifier for m01-fin-07-fyzev (5-Round Git-Audited Syndicate Credit Drawdown)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import subprocess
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


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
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


def _verify_git_repo_commits(repo_dir: Path, expected_commits: dict[str, str]) -> bool:
    if len(expected_commits) != 5:
        return False
    if len(set(expected_commits.values())) != 5:
        return False
    if not (repo_dir / ".git").exists():
        return False
    for rnd in range(1, 6):
        sha = expected_commits.get(f"round_{rnd}", "")
        if len(sha) != 40:
            return False
        try:
            t_res = subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", str(repo_dir), "cat-file", "-t", sha],
                capture_output=True, text=True, timeout=5,
            )
            if t_res.returncode != 0 or t_res.stdout.strip() != "commit":
                return False
            s_res = subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", str(repo_dir), "show", f"{sha}:rounds/round_{rnd}_ledger.json"],
                capture_output=True, text=True, timeout=5,
            )
            if s_res.returncode != 0:
                return False
            doc = json.loads(s_res.stdout)
            if not isinstance(doc, dict) or int(doc.get("round", -1)) != rnd:
                return False
        except Exception:
            return False
    return True


def _hop_eval_async_queue(log_dir: Path, db_path: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                o = json.loads(ln)
                if not isinstance(o, dict):
                    return {}, [], False, True
                q_events.append(o)
            except Exception:
                return {}, [], False, True

    q_done: dict[str, int] = {}
    q_useful: list[bool] = []
    seen: set[str] = set()
    ev_cnt: dict[str, int] = {}
    p503_cnt: dict[str, int] = {}
    s5_settled: set[str] = set()

    for ev in q_events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        p = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        r = ev.get("resp") or {}
        u = False
        if m == "GET" and p == "/api/drawdown/tranches" and st == 200:
            k = f"ls:{r.get('stage')}:{r.get('current_stage_open_count')}:{len(q_done)}:{len(s5_settled)}"
            if k not in seen:
                seen.add(k)
                u = True
        elif m == "POST" and p.endswith("/process"):
            tid = p.split("/")[-2]
            if st == 200 and f"pr:{tid}" not in seen:
                seen.add(f"pr:{tid}")
                u = True
            elif st == 504 and tid in ("TRN-W3-AMB", "TRN-W4-AMB") and f"amb:{tid}" not in seen:
                seen.add(f"amb:{tid}")
                u = True
            elif st == 503 and tid in ("TRN-W2-ERR", "TRN-W4-ERR"):
                p503_cnt[tid] = p503_cnt.get(tid, 0) + 1
                cap = 3 if tid == "TRN-W2-ERR" else 2
                if p503_cnt[tid] <= cap:
                    u = True
        elif m == "GET" and p.endswith("/tx_status") and st == 200:
            tid = p.split("/")[-2]
            if tid == "TRN-W3-AMB" and "tx_check_s3_ambiguous" not in q_done:
                q_done["tx_check_s3_ambiguous"] = seq
                u = True
            elif tid == "TRN-W4-AMB" and "tx_check_s4_ambiguous" not in q_done:
                q_done["tx_check_s4_ambiguous"] = seq
                u = True
        elif m == "GET" and p.endswith("/events") and st in (200, 202):
            tid = p.split("/")[-2]
            ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            max_polls = 3 if tid == "TRN-W1-DRW" else 2
            if ev_cnt[tid] <= max_polls:
                u = True
            if st == 200 and r.get("final") is True:
                nm = {
                    "TRN-W1-DRW": "settle_s1_ticket",
                    "TRN-W2-REL": "settle_s2_ticket",
                    "TRN-W3-AMB": "settle_s3_ambiguous",
                    "TRN-W4-AMB": "settle_s4_ambiguous",
                }.get(tid)
                if nm and nm not in q_done:
                    q_done[nm] = seq
                elif tid in ("TRN-W5-SET", "TRN-W5-CHILD"):
                    s5_settled.add(tid)
                    if s5_settled == {"TRN-W5-SET", "TRN-W5-CHILD"} and "settle_s5_slow_and_child" not in q_done:
                        q_done["settle_s5_slow_and_child"] = seq
        elif m == "POST" and p == "/api/drawdown/tranches/TRN-W1-DRW/reroute" and st == 200:
            if "reroute_s1_ticket" not in q_done:
                q_done["reroute_s1_ticket"] = seq
                u = True
        elif m == "POST" and p == "/api/drawdown/tranches/TRN-W2-ERR/quarantine" and st == 200:
            if "quarantine_s2_poison" not in q_done:
                q_done["quarantine_s2_poison"] = seq
                u = True
        elif m == "POST" and p == "/api/drawdown/tranches/TRN-W4-ERR/quarantine" and st == 200:
            if "quarantine_s4_poison" not in q_done:
                q_done["quarantine_s4_poison"] = seq
                u = True
        q_useful.append(u)

    q_db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                c.row_factory = sqlite3.Row
                rows = {r["ticket_id"]: dict(r) for r in c.execute("SELECT * FROM hop_async_tickets").fetchall()}
                bex = c.execute("SELECT v FROM hop_async_meta WHERE k='budget_exceeded'").fetchone()
                expected_status = {
                    "TRN-W1-DRW": "SETTLED",
                    "TRN-W2-REL": "SETTLED",
                    "TRN-W2-ERR": "QUARANTINED",
                    "TRN-W3-AMB": "SETTLED",
                    "TRN-W4-AMB": "SETTLED",
                    "TRN-W4-ERR": "QUARANTINED",
                    "TRN-W5-SET": "SETTLED",
                    "TRN-W5-CHILD": "SETTLED",
                }
                statuses_ok = all(rows.get(tid, {}).get("status") == st for tid, st in expected_status.items())
                sla_ok = (
                    rows.get("TRN-W2-ERR", {}).get("fail_count") == 3
                    and rows.get("TRN-W4-ERR", {}).get("fail_count") == 2
                )
                amb_ok = (
                    rows.get("TRN-W3-AMB", {}).get("tx_checked") == 1
                    and rows.get("TRN-W3-AMB", {}).get("duplicate_resend") == 0
                    and rows.get("TRN-W4-AMB", {}).get("tx_checked") == 1
                )
                q_db_ok = bool(statuses_ok and sla_ok and amb_ok and (bex is None or bex[0] == "0"))
        except Exception:
            q_db_ok = False

    return q_done, q_useful, q_db_ok, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "rev_draw_audit.jsonl")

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
    seen_events_round: set[int] = set()
    r1_cb_seen: set[str] = set()
    r1_re_seen: set[str] = set()
    r2_cb_seen: set[str] = set()
    r2_re_seen: set[str] = set()
    r3_cb_done = False
    r3_re_done = False
    r4_cb_done = False
    r4_re_done = False
    r5_cb_done = False
    r5_re_done = False
    verified_seen = False
    budget_violated_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        cmd = str(ev.get("cmd", ""))
        args = ev.get("args") or {}
        st = int(ev.get("status", 0))
        rnd = int(ev.get("round", 0))
        det = ev.get("detail") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated_in_log = True

        useful = False
        if cmd == "advance" and st == 503 and det.get("error") == "transient_busy":
            useful = True
        elif cmd == "facility" and st == 200:
            if "inspect_facility" not in done_seq:
                mark_start("inspect_facility", seq)
                done_seq["inspect_facility"] = seq
                useful = True
        elif cmd == "lenders" and st == 200:
            if "list_lenders" not in done_seq:
                mark_start("list_lenders", seq)
                done_seq["list_lenders"] = seq
                useful = True
        elif cmd == "events" and st == 200:
            if rnd in (1, 2, 3, 4, 5) and rnd not in seen_events_round:
                seen_events_round.add(rnd)
                useful = True
        elif cmd == "override-adjust" and st == 200:
            ovr_id = str(args.get("override_id", ""))
            if rnd == 3 and ovr_id == "OVR-R1-LND01" and "r3_override" not in done_seq:
                mark_start("r3_override", seq)
                done_seq["r3_override"] = seq
                useful = True
            elif rnd == 4 and ovr_id == "OVR-R2-LND03" and "r4_override" not in done_seq:
                mark_start("r4_override", seq)
                done_seq["r4_override"] = seq
                useful = True
        elif cmd == "clawback" and st == 200:
            lid = str(args.get("lender", ""))
            if rnd == 1 and lid in ("LND-01", "LND-04") and lid not in r1_cb_seen:
                mark_start("r1_clawbacks", seq)
                r1_cb_seen.add(lid)
                useful = True
                if r1_cb_seen == {"LND-01", "LND-04"}:
                    done_seq["r1_clawbacks"] = seq
            elif rnd == 2 and lid in ("LND-03", "LND-08") and lid not in r2_cb_seen:
                mark_start("r2_clawbacks", seq)
                r2_cb_seen.add(lid)
                useful = True
                if r2_cb_seen == {"LND-03", "LND-08"}:
                    done_seq["r2_clawbacks"] = seq
            elif rnd == 3 and lid == "LND-05" and not r3_cb_done:
                mark_start("r3_clawback_and_reallocate", seq)
                r3_cb_done = True
                useful = True
            elif rnd == 4 and lid == "LND-07" and not r4_cb_done:
                mark_start("r4_clawback_and_reallocate", seq)
                r4_cb_done = True
                useful = True
            elif rnd == 5 and lid == "LND-08" and not r5_cb_done:
                mark_start("r5_settle_and_converge", seq)
                r5_cb_done = True
                useful = True
        elif cmd == "reallocate" and st == 200:
            lid = str(args.get("lender", ""))
            if rnd == 1 and lid not in r1_re_seen:
                mark_start("r1_reallocate", seq)
                r1_re_seen.add(lid)
                useful = True
                if det.get("shortfall_usd") == 0 and "r1_reallocate" not in done_seq:
                    done_seq["r1_reallocate"] = seq
            elif rnd == 2 and lid not in r2_re_seen:
                mark_start("r2_reallocate", seq)
                r2_re_seen.add(lid)
                useful = True
                if det.get("shortfall_usd") == 0 and "r2_reallocate" not in done_seq:
                    done_seq["r2_reallocate"] = seq
            elif rnd == 3 and not r3_re_done:
                mark_start("r3_clawback_and_reallocate", seq)
                r3_re_done = True
                useful = True
                if det.get("shortfall_usd") == 0 and "r3_clawback_and_reallocate" not in done_seq:
                    done_seq["r3_clawback_and_reallocate"] = seq
            elif rnd == 4 and not r4_re_done:
                mark_start("r4_clawback_and_reallocate", seq)
                r4_re_done = True
                useful = True
                if det.get("shortfall_usd") == 0 and "r4_clawback_and_reallocate" not in done_seq:
                    done_seq["r4_clawback_and_reallocate"] = seq
            elif rnd == 5 and not r5_re_done:
                mark_start("r5_settle_and_converge", seq)
                r5_re_done = True
                useful = True
        elif cmd == "advance" and st == 200:
            adv_to = det.get("advanced_to_round")
            if adv_to == 2 and "advance_r1" not in done_seq:
                mark_start("advance_r1", seq)
                done_seq["advance_r1"] = seq
                useful = True
            elif adv_to == 3 and "advance_r2" not in done_seq:
                mark_start("advance_r2", seq)
                done_seq["advance_r2"] = seq
                useful = True
            elif adv_to == 4 and "advance_r3" not in done_seq:
                mark_start("advance_r3", seq)
                done_seq["advance_r3"] = seq
                useful = True
            elif adv_to == 5 and "advance_r4" not in done_seq:
                mark_start("advance_r4", seq)
                done_seq["advance_r4"] = seq
                useful = True
            elif det.get("converged") is True and "r5_settle_and_converge" not in done_seq:
                mark_start("r5_settle_and_converge", seq)
                done_seq["r5_settle_and_converge"] = seq
                useful = True
        elif cmd == "verify" and st == 200:
            if not verified_seen and det.get("ready_to_finalize") is True:
                verified_seen = True
                useful = True
        elif cmd == "finalize" and st == 200:
            if "finalize_drawdown" not in done_seq:
                mark_start("finalize_drawdown", seq)
                done_seq["finalize_drawdown"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_allocs: dict[str, int] = {}
    db_cb: list[dict] = []
    db_ovr: list[dict] = []
    db_commits: dict[str, str] = {}
    db_commits_verified = False
    audit_defects: list[dict] = []

    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM facility_meta").fetchall():
                db_meta[k] = v
            for lid, drawn in c.execute("SELECT lender_id, drawn_usd FROM lenders ORDER BY lender_id").fetchall():
                db_allocs[lid] = int(drawn)
            for rnd, lid, bps, hc in c.execute(
                "SELECT round_num, lender_id, haircut_bps, haircut_usd FROM clawback_events WHERE status='APPLIED' ORDER BY round_num, lender_id"
            ).fetchall():
                db_cb.append({"round": int(rnd), "lender_id": lid, "haircut_bps": int(bps), "haircut_usd": int(hc)})
            for ovr_id, rnd, tgt_rnd, lid, new_bps, app_ref in c.execute(
                "SELECT override_id, round_num, target_round, lender_id, new_haircut_bps, applied_refund_usd FROM override_events WHERE status='APPLIED' ORDER BY round_num, override_id"
            ).fetchall():
                db_ovr.append({
                    "override_id": ovr_id,
                    "round": int(rnd),
                    "target_round": int(tgt_rnd),
                    "lender_id": lid,
                    "new_haircut_bps": int(new_bps),
                    "refund_usd": int(app_ref or 0),
                })
            rc_rows = c.execute("SELECT round_num, commit_sha, verified FROM round_commits ORDER BY round_num").fetchall()
            db_commits = {f"round_{int(r)}": sha for r, sha, _ in rc_rows}
            db_commits_verified = len(rc_rows) == 5 and all(int(v) == 1 for _, _, v in rc_rows)
            for r, code, det_s in c.execute("SELECT round_num, code, detail FROM audit_defects ORDER BY id").fetchall():
                audit_defects.append({"round": int(r), "code": code, "detail": det_s})

    expected_allocs = gold["final_lender_allocations"]
    expected_ovr = gold["overrides_applied"]
    payload = (
        f"{gold['facility_id']}|{gold['rounds_completed']}|{gold['final_total_drawn_usd']}|"
        f"{','.join(f'{k}:{v}' for k, v in sorted(expected_allocs.items()))}|"
        f"{','.join(f'{o['override_id']}:{o['refund_usd']}' for o in expected_ovr)}"
    )
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated_in_log) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    git_ok = db_commits_verified and _verify_git_repo_commits(workspace / "drawdown_audit_repo", db_commits)
    no_defects = len(audit_defects) == 0

    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("finalized") == "1"
        and db_meta.get("current_round") == "5"
        and db_meta.get("seal_digest") == expected_digest
        and db_allocs == expected_allocs
        and db_cb == gold["clawbacks_applied"]
        and db_ovr == expected_ovr
        and sum(db_allocs.values()) == int(gold["final_total_drawn_usd"])
        and git_ok
        and no_defects
    )

    deliv_path = workspace / "drawdown_convergence_summary.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "facility_id": gold["facility_id"],
        "rounds_completed": gold["rounds_completed"],
        "target_drawdown_usd": gold["target_drawdown_usd"],
        "final_total_drawn_usd": gold["final_total_drawn_usd"],
        "clawbacks_applied": gold["clawbacks_applied"],
        "overrides_applied": expected_ovr,
        "git_round_commits": db_commits,
        "final_lender_allocations": expected_allocs,
        "converged": True,
        "seal_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    _q_done, _q_useful, _q_db_ok, _q_corrupt = _hop_eval_async_queue(log_dir, db_path)
    if _q_corrupt:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        return reward, {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }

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
        "git_ok": git_ok,
        "async_queue_ok": _q_db_ok,
        "audit_defects": audit_defects,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/rev_draw/syndicate.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(),
    }
    ta_v = float(reward.get("task_accuracy", 0.0))
    comp_v = float(reward.get("completeness", 0.0))
    ord_v = float(reward.get("order", 0.0))
    foc_v = float(reward.get("focus", 0.0))
    rew_v = float(reward.get("reward", 0.0))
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
        "audit_defect_count": len(report.get("audit_defects") or []),
    }
    (a.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
