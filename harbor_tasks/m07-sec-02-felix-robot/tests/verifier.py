#!/usr/bin/env python3
"""Verifier for m07-sec-02-felix-robot."""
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
    events, log_corrupted = load_jsonl(log_dir / "sbom_gate_audit.jsonl")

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
            "sealed_without_readback": False,
            "total_calls": 0,
        }

    first_seen: dict[str, int] = {}
    valid_calls = 0
    sealed_without_readback = False

    for idx, ev in enumerate(events, start=1):
        m = ev.get("method")
        p = ev.get("path", "")
        st = int(ev.get("status", 0))
        note = ev.get("note", "")
        resp = ev.get("resp") or {}

        if st != 200:
            continue

        node = None
        if m == "GET" and p == "/v1/images":
            node = "list_release_images"
        elif m == "GET" and p == "/v1/sboms":
            node = "fetch_sbom_inventory"
        elif m == "GET" and p == "/v1/policy":
            node = "fetch_admission_policy"
        elif m == "GET" and p == "/v1/waivers":
            node = "fetch_cve_waivers"
        elif m == "POST" and p == "/v1/evaluate":
            node = "evaluate_sbom_compliance"
        elif m == "POST" and p == "/v1/sign":
            node = "sign_eligible_images"
        elif m == "GET" and p == "/v1/registry/sync-status" and resp.get("ready_for_readback") is True:
            node = "poll_registry_sync"
        elif m == "GET" and p == "/v1/registry/readback":
            if resp.get("all_verified") is False:
                node = "readback_registry_signatures"
            elif resp.get("all_verified") is True:
                node = "verify_clean_admission"
        elif m == "POST" and p == "/v1/sign/resign":
            node = "resign_unverified_image"
        elif m == "POST" and p == "/v1/release/seal":
            if note == "SEAL_WITHOUT_READBACK":
                sealed_without_readback = True
            node = "seal_release_gate"

        if node is not None:
            valid_calls += 1
            first_seen.setdefault(node, idx)

    deliv_path = workspace / "sbom_admission_certificate.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    if deliv is not None:
        first_seen["write_admission_report"] = len(events) + 1

    db_path = state_dir / "sbom_gate.db"
    db_ok = False
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        try:
            sig_rows = conn.execute(
                "SELECT image_id, cosign_sig, rekor_verified, resigned FROM signed_images ORDER BY image_id"
            ).fetchall()
            rej_rows = dict(conn.execute("SELECT image_id, reason FROM rejected_images").fetchall())
            meta = dict(conn.execute("SELECT k, v FROM gate_meta").fetchall())
        finally:
            conn.close()
        sig_map = {r[0]: r[1] for r in sig_rows}
        all_rekor = all(int(r[2]) == 1 for r in sig_rows)
        resigned_ids = [r[0] for r in sig_rows if int(r[3]) == 1]
        db_ok = (
            sig_map == gt["expected_db_signatures"]
            and all_rekor
            and rej_rows == gt["expected_deliverable"]["rejected_images"]
            and resigned_ids == [gt["expected_resigned_image"]]
            and meta.get("readback_verified") == "1"
            and meta.get("sealed") == "1"
            and meta.get("release_seal") == gt["expected_seal"]
        )

    readback_before_seal = (
        "verify_clean_admission" in first_seen
        and "seal_release_gate" in first_seen
        and first_seen["verify_clean_admission"] < first_seen["seal_release_gate"]
    )
    ta = (
        1.0
        if (
            deliv == gt["expected_deliverable"]
            and db_ok
            and readback_before_seal
            and not sealed_without_readback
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
        "sealed_without_readback": sealed_without_readback,
        "db_ok": db_ok,
        "readback_before_seal": readback_before_seal,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/sbom_gate"))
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
    _hop_ensure_trigger_report(Path(args.out_dir), 'm07-sec-02-felix-robot', 'M07')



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
