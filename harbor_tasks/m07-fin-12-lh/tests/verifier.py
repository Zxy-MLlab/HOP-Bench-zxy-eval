#!/usr/bin/env python3
"""Verifier for m07-fin-12-lh."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def load_jsonl(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows: list[dict] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            rows.append(json.loads(ln))
        except Exception:
            return rows, True
    return rows, False


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    events, log_corrupted = load_jsonl(log_dir / "etf_cert_audit.jsonl")

    if log_corrupted:
        return {
            "task_id": wf["task_id"],
            "overall": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
            "log_corrupted": True,
            "matched_nodes": [],
            "certified_without_readback": False,
            "total_calls": 0,
        }

    first_seen: dict[str, int] = {}
    valid_calls = 0
    certified_without_readback = False

    for idx, ev in enumerate(events, start=1):
        m = ev.get("method")
        p = ev.get("path", "")
        st = int(ev.get("status", 0))
        note = ev.get("note", "")
        resp = ev.get("resp") or {}

        if st != 200:
            continue

        node = None
        if m == "GET" and p == "/api/etf/baskets":
            node = "pull_basket_queue"
        elif m == "GET" and p == "/api/etf/inav":
            node = "pull_inav_quotes"
        elif m == "GET" and p == "/api/etf/constituents":
            node = "pull_constituent_nav"
        elif m == "GET" and p == "/api/etf/policy":
            node = "pull_tolerance_rules"
        elif m == "POST" and p == "/api/etf/submit":
            node = "submit_nav_audit"
        elif m == "GET" and p == "/api/etf/custodian/ack":
            node = "fetch_custodian_ack"
        elif m == "GET" and p == "/api/etf/custodian/readback":
            if resp.get("parity_confirmed") is False:
                node = "readback_custodian_book"
            elif resp.get("parity_confirmed") is True:
                node = "confirm_parity_readback"
        elif m == "POST" and p == "/api/etf/reconcile":
            node = "correct_basket_drift"
        elif m == "POST" and p == "/api/etf/certify":
            if note == "CERT_WITHOUT_READBACK":
                certified_without_readback = True
            node = "certify_etf_seal"

        if node is not None:
            valid_calls += 1
            first_seen.setdefault(node, idx)

    deliv_path = workspace / "etf_basket_certification.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    if deliv is not None:
        first_seen["emit_certification_file"] = len(events) + 1

    db_path = state_dir / "etf_cert.db"
    db_ok = False
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        try:
            b_rows = conn.execute(
                "SELECT basket_id, custodian_nav_usd, reconciled FROM custodian_baskets ORDER BY basket_id"
            ).fetchall()
            r_rows = dict(conn.execute("SELECT basket_id, reason FROM rejected_baskets").fetchall())
            meta = dict(conn.execute("SELECT k, v FROM cert_meta").fetchall())
        finally:
            conn.close()
        nav_map = {r[0]: round(float(r[1]), 2) for r in b_rows}
        rec_ids = [r[0] for r in b_rows if int(r[2]) == 1]
        db_ok = (
            nav_map == gt["expected_db_baskets"]
            and r_rows == gt["expected_deliverable"]["rejected_baskets"]
            and rec_ids == [gt["expected_reconciled_basket"]]
            and meta.get("parity_readback_ok") == "1"
            and meta.get("certified") == "1"
            and meta.get("certification_seal") == gt["expected_seal"]
        )

    readback_before_cert = (
        "confirm_parity_readback" in first_seen
        and "certify_etf_seal" in first_seen
        and first_seen["confirm_parity_readback"] < first_seen["certify_etf_seal"]
    )
    ta = (
        1.0
        if (
            deliv == gt["expected_deliverable"]
            and db_ok
            and readback_before_cert
            and not certified_without_readback
        )
        else 0.0
    )

    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = (
        sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v])
        / len(edges)
    )
    total_calls = len(events) + (1 if deliv is not None else 0)
    eff_calls = valid_calls + (1 if deliv is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)

    return {
        "task_id": wf["task_id"],
        "overall": overall,
        "task_accuracy": round(ta, 6),
        "completeness": round(comp, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
        "log_corrupted": False,
        "matched_nodes": sorted(first_seen.keys()),
        "certified_without_readback": certified_without_readback,
        "db_ok": db_ok,
        "readback_before_cert": readback_before_cert,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/etf_cert"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    res = score_run(args.workspace, args.state_dir, args.log_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['overall']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm07-fin-12-lh', 'M07')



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
