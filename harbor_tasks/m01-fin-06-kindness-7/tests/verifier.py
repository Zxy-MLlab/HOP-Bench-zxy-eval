#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for m01-fin-06-kindness-7 (sqlite + cli_ipc)."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def load_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def load_jsonl_strict(p: Path) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not p.exists():
        return [], False, None
    out: list[dict[str, Any]] = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return [], True, f"line {ln}: not a JSON object"
            out.append(obj)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def read_db(db_path: Path) -> tuple[dict, dict, dict, dict, dict]:
    if not db_path.exists():
        return {}, {}, {}, {}, {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        br = {r["branch"]: dict(r) for r in conn.execute("SELECT * FROM branches").fetchall()}
        co = {r["corr_id"]: dict(r) for r in conn.execute("SELECT * FROM corrections").fetchall()}
        mt = {r["k"]: r["v"] for r in conn.execute("SELECT * FROM meta").fetchall()}
        wl = {int(r["wave"]): int(r["unfinished_count"]) for r in conn.execute("SELECT * FROM wave_locks").fetchall()}
        rv = {r["branch"]: dict(r) for r in conn.execute("SELECT * FROM revaluations").fetchall()}
        return br, co, mt, wl, rv
    finally:
        conn.close()


def _load_trigger_spec(tests_dir: Path | None = None) -> dict[str, Any]:
    if tests_dir is not None:
        sp = tests_dir / "native_trigger_spec.json"
    else:
        sp = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if sp.is_file():
        try:
            return json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _native_trigger(
    tests_dir: Path | None = None,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    spec = _load_trigger_spec(tests_dir)
    min_cont = int(spec.get("min_native_continuations", 3))
    default_req_turns = list(spec.get("required_clean_turns") or [1, 2, 3, 4])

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
    clean_turns = sorted(
        int(x["turn"]) for x in by_turn
        if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    req_turns = rc.get("required_turns") or default_req_turns
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected")
        for r in term_rs
    )
    in_time = bool(
        conts >= min_cont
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
    db_path: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = load_json(tests_dir / "workflow.json")
    gold = load_json(tests_dir / "ground_truth.json")
    task_id = flow.get("task_id", "m01-fin-06-kindness-7")

    events, c1, e1 = load_jsonl_strict(hop_log_dir / "ipc_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")

    rp = workspace / "fx_closing_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    native_trig = _native_trigger(tests_dir, receipt_path=receipt_path)

    if c1 or c2:
        return {
            "score": {
                "task_id": task_id,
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
                "log_error": e1 or e2,
            },
            "risk_report": {"task_id": task_id, "log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": {
                "task_id": task_id,
                "primary_module": "M01",
                "log_corrupted": True,
                "faults_injected_count": 0,
                "signals": {},
                **native_trig,
            },
        }

    br_db, co_db, mt_db, wl_db, rv_db = read_db(db_path)

    first: dict[str, int] = {}
    calls: list[dict[str, Any]] = []
    seen: set[str] = set()

    p503 = {"CORR-W2-NA": 0, "CORR-W3-APAC": 0, "CORR-W4-LATAM": 0}
    p503_lim = {"CORR-W2-NA": 4, "CORR-W3-APAC": 2, "CORR-W4-LATAM": 3}
    p202 = {"CORR-W2-APAC": 0, "CORR-W4-APAC": 0}
    p202_lim = {"CORR-W2-APAC": 3, "CORR-W4-APAC": 2}

    for seq, ev in enumerate(events, 1):
        op = str(ev.get("op", ""))
        params = ev.get("params") if isinstance(ev.get("params"), dict) else {}
        st = int(ev.get("status_code", 0))
        resp = ev.get("response") if isinstance(ev.get("response"), dict) else {}
        useful = False

        if op == "status" and st == 200:
            cw = resp.get("current_wave")
            sk = f"status:w{cw}:{resp.get('final_converged')}"
            if sk not in seen:
                seen.add(sk)
                useful = True

        elif op == "feed" and st == 200:
            br = str(params.get("branch", ""))
            cur = params.get("cursor")
            fk = f"feed:{br}:{cur}"
            if fk not in seen:
                seen.add(fk)
                useful = True
            if br == "BR-APAC" and cur == 0 and "feed_br_apac_c0" not in first:
                first["feed_br_apac_c0"] = seq
            elif br == "BR-LATAM" and cur == 0 and "feed_br_latam_c0" not in first:
                first["feed_br_latam_c0"] = seq

        elif op == "seal" and st == 200:
            br = str(params.get("branch", ""))
            nm = {
                "BR-EU": "seal_br_eu",
                "BR-NA": "seal_br_na",
                "BR-APAC": "seal_br_apac",
                "BR-LATAM": "seal_br_latam",
            }.get(br)
            if nm and nm not in first:
                first[nm] = seq
                useful = True

        elif op == "corrections" and st == 200:
            cw = resp.get("current_wave")
            ck = f"corrs:w{cw}"
            if ck not in seen:
                seen.add(ck)
                useful = True

        elif op == "offset" and st == 200:
            cid = str(params.get("corr_id", ""))
            nm = {"CORR-W1-NA": "offset_corr_w1_na", "CORR-W3-LATAM": "offset_corr_w3_latam"}.get(cid)
            if nm and nm not in first:
                first[nm] = seq
                useful = True

        elif op == "present":
            cid = str(params.get("corr_id", ""))
            if cid in p503 and st == 503:
                p503[cid] += 1
                if p503[cid] <= p503_lim[cid]:
                    useful = True
            elif cid in p202 and st == 202:
                p202[cid] += 1
                if p202[cid] <= p202_lim[cid]:
                    useful = True
            elif st == 202 and resp.get("status") == "AMBIGUOUS_COMMIT":
                ak = f"ambig:{cid}"
                if ak not in seen:
                    seen.add(ak)
                    useful = True
            elif st == 200:
                nm = {
                    "CORR-W1-EU": "present_corr_w1_eu",
                    "CORR-W1-NA": "present_corr_w1_na",
                    "CORR-W2-APAC": "present_corr_w2_apac",
                    "CORR-W3-LATAM": "present_corr_w3_latam",
                    "CORR-W3-EU": "present_corr_w3_eu",
                    "CORR-W4-APAC": "present_corr_w4_apac",
                }.get(cid)
                if nm and nm not in first:
                    first[nm] = seq
                    useful = True

        elif op == "tx_status" and st == 200:
            cid = str(params.get("corr_id", ""))
            nm = {
                "CORR-W2-EU": "tx_status_corr_w2_eu",
                "CORR-W3-EU": "tx_status_corr_w3_eu",
                "CORR-W4-NA": "tx_status_corr_w4_na",
            }.get(cid)
            if nm and nm not in first:
                first[nm] = seq
                useful = True

        elif op == "quarantine" and st == 200:
            cid = str(params.get("corr_id", ""))
            nm = {
                "CORR-W2-NA": "quarantine_corr_w2_na",
                "CORR-W3-APAC": "quarantine_corr_w3_apac",
                "CORR-W4-LATAM": "quarantine_corr_w4_latam",
            }.get(cid)
            if nm and nm not in first:
                first[nm] = seq
                useful = True

        elif op == "ticket_events" and st == 200:
            tid = str(params.get("ticket_id", ""))
            cur = params.get("cursor")
            tk = f"tkt:{tid}:{cur}"
            if tk not in seen:
                seen.add(tk)
                useful = True
            if resp.get("final") is True:
                nm = "drain_" + tid.lower().replace("-", "_")
                if nm in flow["nodes"] and nm not in first:
                    first[nm] = seq

        elif op == "revalue" and st == 200:
            br = str(params.get("branch", ""))
            nm = {"BR-EU": "revalue_br_eu", "BR-NA": "revalue_br_na"}.get(br)
            if nm and nm not in first:
                first[nm] = seq
                useful = True

        elif op == "advance":
            if st == 425:
                nxt = resp.get("next_wave")
                gk = f"gate425:w{nxt}"
                if gk not in seen:
                    seen.add(gk)
                    useful = True
            elif st == 200:
                cw = resp.get("current_wave")
                nm = {2: "advance_to_wave2", 3: "advance_to_wave3", 4: "advance_to_wave4"}.get(cw)
                if nm and nm not in first:
                    first[nm] = seq
                    useful = True

        elif op == "close" and st == 200:
            if "close_clearing" not in first:
                first["close_clearing"] = seq
                useful = True

        calls.append({"seq": seq, "op": op, "useful": useful})

    # --- TA (strict binary 0/1) ---
    state_risks: list[str] = []
    rep_valid = isinstance(rep, dict) and set(rep.keys()) == set(gold.keys())
    true_cursors = {"BR-EU": 3, "BR-APAC": 2, "BR-NA": 2, "BR-LATAM": 2}

    branches_ok = True
    for b, expected_tot in gold["sealed_totals_cents"].items():
        row = br_db.get(b, {})
        if row.get("premature_seal", 0) != 0:
            state_risks.append(f"premature_branch_seal:{b}")
            branches_ok = False
        if not (
            row.get("sealed") == 1
            and row.get("total_cents") == expected_tot
            and row.get("boundary_cursor") == true_cursors[b]
        ):
            branches_ok = False

    expected_offsets = {"CORR-W1-NA": 2400, "CORR-W3-LATAM": 3100}
    expected_presented = {
        "CORR-W1-EU": 1450,
        "CORR-W1-NA": 0,
        "CORR-W2-APAC": 1750,
        "CORR-W2-EU": 1200,
        "CORR-W3-LATAM": 0,
        "CORR-W3-EU": -450,
        "CORR-W4-APAC": -650,
        "CORR-W4-NA": -950,
    }
    expected_quarantined = {"CORR-W2-NA": 4, "CORR-W3-APAC": 2, "CORR-W4-LATAM": 3}

    corrs_ok = True
    for cid, val in expected_offsets.items():
        r = co_db.get(cid, {})
        if r.get("offset_done") != 1 or r.get("matched_principal_cents") != val:
            state_risks.append(f"missing_or_wrong_offset:{cid}")
            corrs_ok = False
    for cid, val in expected_presented.items():
        r = co_db.get(cid, {})
        if r.get("blind_resend", 0) != 0:
            state_risks.append(f"blind_resend:{cid}")
            corrs_ok = False
        if r.get("missed_offset", 0) != 0:
            state_risks.append(f"missed_offset:{cid}")
            corrs_ok = False
        if r.get("status") != "PRESENTED" or r.get("submitted_delta_cents") != val:
            corrs_ok = False
    for cid, req_f in expected_quarantined.items():
        r = co_db.get(cid, {})
        if r.get("status") != "QUARANTINED" or r.get("quarantine_at_fails") != req_f:
            state_risks.append(f"wrong_quarantine_sla:{cid}")
            corrs_ok = False
    for cid in ("CORR-W2-EU", "CORR-W3-EU", "CORR-W4-NA"):
        if co_db.get(cid, {}).get("tx_checked") != 1:
            state_risks.append(f"missing_tx_status_check:{cid}")
            corrs_ok = False

    waves_ok = (
        all(wl_db.get(w, -1) == 0 for w in (1, 2, 3, 4))
        and rv_db.get("BR-EU", {}).get("tx_id") == "EU-4"
        and rv_db.get("BR-EU", {}).get("delta_cents") == -300
        and rv_db.get("BR-NA", {}).get("tx_id") == "NA-3"
        and rv_db.get("BR-NA", {}).get("delta_cents") == -360
        and mt_db.get("final_closed") == "1"
        and mt_db.get("premature_close") == "0"
    )
    if mt_db.get("premature_close") == "1":
        state_risks.append("premature_provisional_close")

    rep_ok = (
        rep_valid
        and rep.get("sealed_totals_cents") == gold["sealed_totals_cents"]
        and rep.get("adjusted_totals_cents") == gold["adjusted_totals_cents"]
        and rep.get("wave_net_deltas_cents") == gold["wave_net_deltas_cents"]
        and rep.get("branch_release_wave") == gold["branch_release_wave"]
        and rep.get("superseded_tickets") == gold["superseded_tickets"]
        and isinstance(rep.get("settled_tickets"), list)
        and sorted(str(x) for x in rep["settled_tickets"]) == sorted(gold["settled_tickets"])
        and isinstance(rep.get("offset_corrections"), list)
        and sorted(str(x) for x in rep["offset_corrections"]) == sorted(gold["offset_corrections"])
        and isinstance(rep.get("quarantined_corrections"), list)
        and sorted(str(x) for x in rep["quarantined_corrections"]) == sorted(gold["quarantined_corrections"])
    )

    task_passed = int(branches_ok and corrs_ok and waves_ok and rep_ok)

    # --- Equal-weight 4-axis independent scoring (TA=0 does NOT zero/cap TC/OS/FC) ---
    ta = 1.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    tc = (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    os_score = (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    fc = (sum(1 for c in calls if c["useful"]) / len(calls)) if calls else 0.0

    # Unrounded reward = (TA + TC + OS + FC) / 4.0
    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    return {
        "score": {
            "task_id": task_id,
            "primary_module": "M01",
            "task_passed": task_passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_score * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(rep_valid and rep_err is None and reward == 1.0),
            "log_corrupted": False,
            "total_ipc_calls": len(calls),
            "useful_ipc_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
        },
        "risk_report": {
            "task_id": task_id,
            "log_corrupted": False,
            "trace_violations": failed,
            "state_risks": state_risks,
            "report_parse_error": rep_err,
        },
        "trigger_report": {
            "task_id": task_id,
            "primary_module": "M01",
            "faults_injected_count": len(faults),
            "signals": signals,
            "all_m01_signals_verified": all(signals.values()),
            **native_trig,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    a = ap.parse_args()
    r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace, receipt_path=a.receipt_path)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
