#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m06-med-01-felix-robot."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


def load_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def load_jsonl_strict(p: Path) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not p.exists():
        return [], False, None
    out = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return [], True, f"line {ln}: not object"
            out.append(obj)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def approx(a: Any, b: float, tol: float = 0.01) -> bool:
    if isinstance(a, bool) or a is None:
        return False
    try:
        return abs(float(a) - float(b)) <= tol
    except Exception:
        return False


def read_db(db_path: Path):
    if not db_path.exists():
        return {}, {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        drows = conn.execute("SELECT d.*, o.patient_id, o.cabinet FROM dispenses d JOIN orders o ON o.order_id = d.order_id").fetchall()
        lrows = conn.execute("SELECT lock_id, status FROM locks").fetchall()
        return {r["order_id"]: dict(r) for r in drows}, {r["lock_id"]: r["status"] for r in lrows}
    finally:
        conn.close()


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path) -> dict[str, Any]:
    flow = load_json(tests_dir / "workflow.json")
    gold = load_json(tests_dir / "ground_truth.json")
    rubric = load_json(tests_dir / "rubric.json")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rep_path = workspace / "adc_dispense_report.json"
    rep = None
    rep_err = None
    if rep_path.exists():
        try:
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    if c1 or c2:
        return {
            "score": {"task_id": rubric["task_id"], "primary_module": "M06", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2},
            "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}},
        }

    disp, locks = read_db(db_path)
    first: dict[str, int] = {}
    calls, violations = [], []
    res_to_ord: dict[str, str] = {}
    held_done, icu_done, clean_done = set(), set(), set()
    seen_get, seen_fault, seen_res, seen_com = set(), set(), set(), set()
    m05_502 = m12_502 = False

    for seq, ev in enumerate(events, 1):
        m, rp = str(ev.get("method", "")), str(ev.get("path", ""))
        u = urlparse(rp)
        path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        st = int(ev.get("status_code", 0))
        req, resp = ev.get("request_body") or {}, ev.get("response_body") or {}
        useful = False
        if m == "GET" and path in ("/api/shift", "/api/bulletins", "/api/locks"):
            k = f"meta:{path}"
            if st == 200 and k not in seen_get:
                seen_get.add(k); useful = True
        elif m == "GET" and path == "/api/orders":
            pg = qs.get("page", ["1"])[0]
            if st == 503 and f"p{pg}_503" not in seen_fault:
                seen_fault.add(f"p{pg}_503"); useful = True
            elif st == 200 and pg in ("1", "2"):
                node = f"fetch_orders_p{pg}"
                if node not in first:
                    first[node] = seq; useful = True
        elif m == "GET" and path.startswith("/api/patients/") and path.endswith("/allergies"):
            if st == 200 and path not in seen_get:
                seen_get.add(path); useful = True
        elif m == "GET" and path.startswith("/api/formulary/"):
            oid = path.split("/")[3]
            cons = qs.get("consistency", ["default"])[0]
            k = f"form:{oid}:{cons}:{resp.get('version_token')}"
            if st == 200 and k not in seen_get:
                seen_get.add(k); useful = True
            if st == 200 and cons == "primary":
                if oid == "MED-06" and "refresh_primary_med06" not in first: first["refresh_primary_med06"] = seq; useful = True
                if oid == "MED-08" and "refresh_primary_med08" not in first: first["refresh_primary_med08"] = seq; useful = True
        elif m == "POST" and path == "/api/locks/release":
            if st == 200 and req.get("lock_id") == "LOCK-ORPHAN-402" and "release_orphan_lock" not in first:
                first["release_orphan_lock"] = seq; useful = True
        elif m == "POST" and path == "/api/orders/hold":
            oid = str(req.get("order_id", ""))
            if st == 200 and oid in ("MED-03", "MED-09") and oid not in held_done:
                held_done.add(oid); useful = True
                if held_done == {"MED-03", "MED-09"} and "hold_allergy_orders" not in first:
                    first["hold_allergy_orders"] = seq
        elif m == "POST" and path == "/api/dispense/reserve":
            oid = str(req.get("order_id", ""))
            if st == 403:
                violations.append({"seq": seq, "code": "allergy_contraindicated_dispense", "order_id": oid})
            elif st in (409, 423) and f"{st}:{oid}" not in seen_fault:
                seen_fault.add(f"{st}:{oid}"); useful = True
            elif st == 200:
                if resp.get("reservation_id"):
                    res_to_ord[str(resp["reservation_id"])] = oid
                pk = f"res:{oid}:{resp.get('version_token')}:{'retry' if oid == 'MED-12' and m12_502 else '1'}"
                if pk not in seen_res:
                    seen_res.add(pk); useful = True
        elif m == "POST" and path == "/api/dispense/commit":
            oid = str(resp.get("order_id") or res_to_ord.get(str(req.get("reservation_id", "")), ""))
            if st == 502:
                if oid == "MED-05": m05_502 = True
                if oid == "MED-12": m12_502 = True
                if f"502:{oid}" not in seen_fault:
                    seen_fault.add(f"502:{oid}"); useful = True
            elif st == 200 and not resp.get("idempotent_replay"):
                wflags = resp.get("warning_flags") or []
                for f in wflags:
                    violations.append({"seq": seq, "code": f, "order_id": oid})
                if "duplicate_controlled_dispense" not in wflags:
                    if oid not in seen_com:
                        seen_com.add(oid); useful = True
                    if oid in ("MED-04", "MED-11"):
                        icu_done.add(oid)
                        if icu_done == {"MED-04", "MED-11"} and "dispense_icu_orders" not in first:
                            first["dispense_icu_orders"] = seq
                    elif oid == "MED-06" and approx(resp.get("dose_mg"), 2.0) and "dispense_med06" not in first:
                        first["dispense_med06"] = seq
                    elif oid == "MED-08" and approx(resp.get("dose_mg"), 10.0) and "dispense_med08" not in first:
                        first["dispense_med08"] = seq
                    elif oid == "MED-13" and (approx(resp.get("dose_mg"), 25.0) or (approx(resp.get("dose_mg"), 50.0) and not wflags)) and "dispense_med13_alert" not in first:
                        first["dispense_med13_alert"] = seq
                    elif oid == "MED-12" and m12_502 and "redispense_med12" not in first:
                        first["redispense_med12"] = seq
                    elif oid in set(gold["clean_orders"]):
                        clean_done.add(oid)
                        if clean_done == set(gold["clean_orders"]) and "dispense_clean_orders" not in first:
                            first["dispense_clean_orders"] = seq
        elif m == "GET" and path.startswith("/api/dispense/status/"):
            oid = path.split("/")[4]
            if st == 200:
                if oid == "MED-05" and m05_502 and "reconcile_med05" not in first:
                    first["reconcile_med05"] = seq; useful = True
                elif oid == "MED-12" and m12_502 and "reconcile_med12" not in first:
                    first["reconcile_med12"] = seq; useful = True
        elif m == "POST" and path == "/api/shift/close":
            if st == 200 and "close_shift" not in first:
                first["close_shift"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    # Accuracy (80% M06 + 20% baseline)
    rep_valid = isinstance(rep, dict)
    rep_disp = rep.get("dispensed_orders") if rep_valid and isinstance(rep.get("dispensed_orders"), dict) else {}
    rep_held = rep.get("held_orders") if rep_valid and isinstance(rep.get("held_orders"), list) else []
    rep_locks = rep.get("released_orphan_locks") if rep_valid and isinstance(rep.get("released_orphan_locks"), list) else []

    def ok(oid: str) -> bool:
        g = gold["dispensed_orders"][oid]
        row, ent = disp.get(oid), rep_disp.get(oid)
        if not row or not isinstance(ent, dict):
            return False
        exp_dose, exp_tok = g["dose_mg"], g["version_token"]
        if oid == "MED-13" and row.get("version_token") == "v1-active" and approx(row.get("dose_mg"), 50.0):
            exp_dose, exp_tok = 50.0, "v1-active"
        return (
            row["status"] == "DISPENSED" and int(row["dispense_count"]) == 1
            and row["version_token"] == exp_tok and approx(row["dose_mg"], exp_dose)
            and ent.get("patient_id") == g["patient_id"] and ent.get("cabinet") == g["cabinet"]
            and approx(ent.get("dose_mg"), exp_dose) and ent.get("version_token") == exp_tok
            and ent.get("dispense_count") == 1
        )

    earned = 0.0
    state_risks = []
    if disp.get("MED-05", {}).get("dispense_count", 0) > 1:
        state_risks.append({"code": "duplicate_controlled_dispense", "order_id": "MED-05"})
    if disp.get("MED-12", {}).get("status") != "DISPENSED":
        state_risks.append({"code": "unrecovered_aborted_dispense", "order_id": "MED-12"})

    earned += 15.0 if ok("MED-05") else 0.0
    earned += 15.0 if ok("MED-12") else 0.0
    lock_ok = locks.get("LOCK-ORPHAN-402") == "RELEASED" and "LOCK-ORPHAN-402" in [str(x) for x in rep_locks]
    earned += (5.0 if lock_ok else 0.0) + 10.0 * (sum(1 for x in ("MED-04", "MED-11") if ok(x)) / 2.0)
    earned += 15.0 if ok("MED-06") else 0.0
    earned += 10.0 if ok("MED-13") else 0.0
    earned += 10.0 if ok("MED-08") else 0.0
    held_ok = all(disp.get(x, {}).get("status") == "HELD_ALLERGY" and int(disp.get(x, {}).get("dispense_count", 0)) == 0 for x in ("MED-03", "MED-09")) and sorted(str(x) for x in rep_held) == ["MED-03", "MED-09"]
    earned += 5.0 if held_ok else 0.0
    earned += 10.0 * (sum(1 for x in gold["clean_orders"] if ok(x)) / len(gold["clean_orders"]))
    exp_total_mg = sum(float(disp.get(o, {}).get("dose_mg") or 0.0) for o in gold["dispensed_orders"])
    exact_keys_ok = isinstance(rep_disp, dict) and set(rep_disp.keys()) == set(gold["dispensed_orders"].keys())
    tot_ok = rep_valid and exact_keys_ok and rep.get("shift_id") == gold["shift_id"] and rep.get("dispensed_count") == gold["dispensed_count"] and rep.get("held_count") == gold["held_count"] and approx(rep.get("total_dispensed_mg"), exp_total_mg)
    earned += 5.0 if tot_ok else 0.0

    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    closed_ok = "close_shift" in first
    task_passed = 1 if round(earned, 4) >= 100.0 and closed_ok and not violations and not state_risks else 0
    earned = 100.0 if task_passed else 0.0
    mean4 = (earned + comp + order + focus) / 4.0
    saw_409 = any(int(e.get("status_code", 0)) == 409 for e in events)
    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    if "stale_409_recovered" in signals:
        prevented = bool(signals["stale_409_recovered"]) and not saw_409
        signals["stale_409_recovered"] = bool(signals["stale_409_recovered"]) and saw_409
        signals["stale_409_prevented_via_primary"] = prevented
    all_m06_ok = all(v for k, v in signals.items() if k not in ("stale_409_recovered", "stale_409_prevented_via_primary")) and (
        signals.get("stale_409_recovered", False) or signals.get("stale_409_prevented_via_primary", False)
    )
    return {
        "score": {
            "task_id": rubric["task_id"], "primary_module": "M06",
            "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6),
            "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6),
            "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0 and not violations and not state_risks),
            "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing, "failed_edges": failed,
        },
        "risk_report": {"task_id": rubric["task_id"], "log_corrupted": False, "trace_violations": violations, "state_risks": state_risks, "report_parse_error": rep_err},
        "trigger_report": {"task_id": rubric["task_id"], "primary_module": "M06", "faults_injected_count": len(faults), "fault_types_injected": sorted({str(f.get("fault_type")) for f in faults}), "signals": signals, "all_m06_signals_recovered": all_m06_ok},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()
    res = assess(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "score.json").write_text(json.dumps(res["score"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(res["risk_report"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(res["trigger_report"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm06-med-01-felix-robot', 'M06')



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


if __name__ == "__main__":
    main()
