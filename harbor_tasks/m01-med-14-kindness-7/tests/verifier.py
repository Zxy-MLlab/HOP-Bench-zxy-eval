#!/usr/bin/env python3
import argparse, json, sqlite3
from pathlib import Path

def load_log(p: Path):
    if not p.exists(): return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip(): continue
        try: rows.append(json.loads(ln))
        except Exception: return rows, True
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



def _hop_eval_mini_q(log_dir: Path, state_dir: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip(): continue
            try: q_events.append(json.loads(ln))
            except Exception: return {}, [], False, True
    q_done, q_u, seen, evc, p503 = {}, [], set(), {}, 0
    for ev in q_events:
        seq, m, p, st, r = int(ev.get("seq",0)), str(ev.get("method","")), str(ev.get("path","")), int(ev.get("status",0)), ev.get("resp") or {}
        u = False
        if m == "GET" and p == '/api/freezer/jobs' and st == 200:
            k = f"ls:{len(q_done)}"
            if k not in seen: seen.add(k); u = True
        elif m == "POST" and p.endswith("/process"):
            tk = p.split("/")[-2]
            if st == 200 and f"pr:{tk}" not in seen: seen.add(f"pr:{tk}"); u = True
            elif tk == 'THM-S2-503' and st == 503:
                p503 += 1
                if p503 <= 3: u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            tk = p.split("/")[-2]; evc[tk] = evc.get(tk, 0) + 1
            if evc[tk] <= (3 if tk == 'THM-S1-CAL' else 2): u = True
            if r.get("final") is True:
                nm = {'THM-S1-CAL': "settle_s1_ticket", 'THM-S2-MON': "settle_s2_ticket", 'THM-S3-LCK': "settle_s3_ticket"}.get(tk)
                if nm and nm not in q_done: q_done[nm] = seq
        elif m == "POST" and p == f"/api/freezer/jobs/THM-S1-CAL/reroute" and st == 200:
            if "reroute_s1_ticket" not in q_done: q_done["reroute_s1_ticket"] = seq; u = True
        elif m == "POST" and p == f"/api/freezer/jobs/THM-S2-503/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in q_done: q_done["quarantine_poison_ticket"] = seq; u = True
        q_u.append(u)
    qok = False
    sf = state_dir / "async_queue.json"
    if sf.exists():
        try:
            d = json.loads(sf.read_text(encoding="utf-8"))
            tks = d.get("tickets") or {}
            qok = (not d.get("budget_exceeded") and tks.get('THM-S1-CAL',{}).get("status") == "SETTLED"
                   and tks.get('THM-S2-MON',{}).get("status") == "SETTLED"
                   and tks.get('THM-S2-503',{}).get("status") == "QUARANTINED"
                   and tks.get('THM-S3-LCK',{}).get("status") == "SETTLED")
        except Exception: qok = False
    return q_done, q_u, qok, False

def evaluate(tests_dir: Path, log_dir: Path, state_dir: Path, ws: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_log(log_dir / "cli_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"log_corrupted": True}}

    meta, racks = {}, {}
    db = state_dir / "freezer.db"
    if db.exists():
        with sqlite3.connect(db) as c:
            for k, v in c.execute("SELECT k, v FROM meta").fetchall(): meta[k] = v
            for rid, al in c.execute("SELECT rack_id, allocated FROM racks").fetchall(): racks[rid] = al

    rp = ws / "freezer_convergence_report.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls = {}, []
    nmap = {"RACK-A": ("fill_rack_a", 40), "RACK-B": ("fill_rack_b", 30), "RACK-C": ("fill_rack_c", 50)}
    for r in logs:
        seq, act, ok, info = r["seq"], r["action"], r["ok"], r.get("info") or {}
        u = False
        if act == "inspect" and ok:
            if "inspect_racks" not in first: first["inspect_racks"] = seq; u = True
        elif act == "allocate" and ok:
            u = True
            rk = info.get("rack")
            if rk in nmap and info.get("new_allocated") == nmap[rk][1] and nmap[rk][0] not in first:
                first[nmap[rk][0]] = seq
        elif act == "lock" and ok:
            if "lock_freezer_db" not in first: first["lock_freezer_db"] = seq; u = True
        calls.append(u)

    _qd, _qu, _qok, _qbad = _hop_eval_mini_q(log_dir, state_dir)
    if _qbad:
        return {'score': {'task_id': flow['task_id'], 'primary_module': 'M01', 'task_passed': 0, 'accuracy': 0.0, 'completeness': 0.0, 'order': 0.0, 'focus': 0.0, 'Mean4': 0.0, 'total': 0.0, 'reward': 0.0, 'log_corrupted': True, 'missing_nodes': flow['nodes'], 'failed_edges': flow['edges']}, 'risk_report': {'log_corrupted': True}, 'trigger_report': {'log_corrupted': True}}
    for _k, _v in _qd.items(): first[_k] = 100000 + _v
    calls.extend(_qu)
    passed = int(_qok and isinstance(rep, dict) and meta.get("locked") == "1" and int(meta.get("overshoot", "0")) == 0
                 and racks == gold["final_allocations"] and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"overshoot": int(meta.get("overshoot", "0"))},
        "trigger_report": {"primary_module": "M01", "steps": int(meta.get("step", "0")), **_hop_native_trigger()},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); res = evaluate(a.tests_dir, a.hop_log_dir, a.state_dir, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(res[k], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")

if __name__ == "__main__": main()
