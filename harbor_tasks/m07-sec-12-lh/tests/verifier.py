#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m07-sec-12-lh."""
import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import parse_qs

def load_jsonl(p: Path):
    if not p.exists(): return [], False
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip(): continue
        try: rows.append(json.loads(line))
        except Exception: return rows, True
    return rows, False

def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_jsonl(hop_log_dir / "http_audit.jsonl")
    if corrupted:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M07", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "total_http_calls": 0, "useful_http_calls": 0, "missing_nodes": list(flow["nodes"]), "failed_edges": list(flow["edges"])}, "risk_report": {"log_corrupted": True}, "trigger_report": {"log_corrupted": True}}

    rp = workspace / "psirt_disclosure_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e: rep_err = str(e)

    kv = {}
    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        try:
            for k, v in c.execute("SELECT k, v FROM kv").fetchall(): kv[k] = v
        finally: c.close()

    first, ptcs, embs, aprs, ev_curs, pub_seen, calls = {}, set(), set(), set(), set(), 0, []
    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        qs = parse_qs(r.get("query", "")); resp = r.get("resp") or {}
        useful = False
        if m == "GET" and path == "/api/manifest" and st == 200:
            v = qs.get("version", ["1"])[0]
            if v == "1" and "read_manifest_v1" not in first: first["read_manifest_v1"] = seq; useful = True
            elif v == "3" and "read_manifest_v3" not in first: first["read_manifest_v3"] = seq; useful = True
        elif m == "POST" and path == "/api/validate" and st == 200:
            if "trigger_validate" not in first: first["trigger_validate"] = seq; useful = True
        elif m == "GET" and path == "/api/events" and st == 200:
            cur = qs.get("cursor", ["0"])[0]
            if cur not in ev_curs: ev_curs.add(cur); useful = True
            if resp.get("final") is True and "drain_events" not in first: first["drain_events"] = seq
        elif m == "GET" and path.startswith("/api/patches/") and st == 200:
            ref = path.split("/")[-1]
            if ref not in ptcs: ptcs.add(ref); useful = True
        elif m == "GET" and path.startswith("/api/embargo/") and st == 200:
            ref = path.split("/")[-1]
            if ref not in embs: embs.add(ref); useful = True
        elif m == "GET" and path.startswith("/api/approvals/") and st == 200:
            cve = path.split("/")[-1]
            if cve not in aprs: aprs.add(cve); useful = True
        elif m == "POST" and path == "/api/publish" and st == 200:
            pub_seen += 1
            if pub_seen <= 2: useful = True
            if "publish_bundle" not in first: first["publish_bundle"] = seq
        elif m == "GET" and path == "/api/store/primary" and st == 200:
            useful = True
            if resp.get("bundle", {}).get("dispositions") == gold["dispositions"] and "verify_primary_clean" not in first:
                first["verify_primary_clean"] = seq
        elif m == "POST" and path == "/api/signoff" and st == 200:
            if "signoff_bundle" not in first: first["signoff_bundle"] = seq; useful = True
        if len(ptcs) >= 11 and len(embs) == 14 and len(aprs) >= 4 and "check_policies" not in first:
            first["check_policies"] = seq
        calls.append({"seq": seq, "useful": useful})

    pub_pl = json.loads(kv.get("pub_payload", "{}")) if kv.get("pub_payload") else {}
    rep_valid = isinstance(rep, dict)
    task_passed = int(
        rep_valid and kv.get("signed_off") == "1" and kv.get("primary_clean") == "1"
        and kv.get("signoff_seal") == gold["seal"]
        and pub_pl.get("manifest_version") == 3
        and pub_pl.get("dispositions") == gold["dispositions"] and rep == gold
    )
    acc = 100.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M07", "task_passed": task_passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(task_passed == 1 and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": flow["task_id"], "primary_clean": kv.get("primary_clean") == "1"},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M07", "mirror_repaired": int(kv.get("pub_count", "0")) >= 2},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm07-sec-12-lh', 'M07')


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
    if tp.exists():
        try:
            tr = json.loads(tp.read_text(encoding="utf-8"))
        except Exception:
            tr = {}
        tr.setdefault("task_id", task_id)
        tr.setdefault("primary_module", module)
        tr.setdefault("scope", "service_workflow")
        tr.setdefault("service_workflow_triggered", reward_val > 0.0)
        tr.setdefault("module_triggered", False)
        tr.setdefault("native_harness_verified", False)
        tr.setdefault("mechanism_triggered", None)
        tr.setdefault("participated_in_time", None)
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    else:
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


if __name__ == "__main__": main()
