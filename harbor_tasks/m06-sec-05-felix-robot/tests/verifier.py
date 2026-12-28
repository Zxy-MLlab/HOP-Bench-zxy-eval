"""Score the finalized PKI records and successful, causally ordered actions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.request import Request, urlopen


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def score_run(log_dir: Path, tests_dir: Path):
    gold = read_json(tests_dir / "ground_truth.json")
    workflow = read_json(tests_dir / "workflow.json")
    task_id = workflow["task_id"]
    required = workflow["required"]["challenge"]
    edges = workflow["order"]["challenge"]
    evidence_status = "ok"
    trace, events, external, report = [], [], {}, {}
    try:
        trace = rows(log_dir / "normalized_trace.jsonl")
        events = rows(log_dir / "environment_events.jsonl")
        if any(not isinstance(row, dict) for row in trace + events):
            raise ValueError("Non-object evidence row")
        if (log_dir / "external_state.json").exists():
            external = read_json(log_dir / "external_state.json")
        if (log_dir / "deliverable.json").exists():
            report = read_json(log_dir / "deliverable.json")
        if not trace and not report:
            evidence_status = "empty_run"
        elif not trace or trace[-1].get("event_type") != "terminate":
            evidence_status = "incomplete_trace"
        elif not isinstance(external, dict) or not external.get("csrs") or not isinstance(external.get("certificates"), dict):
            evidence_status = "missing_external_state"
    except (OSError, ValueError, TypeError):
        evidence_status = "corrupted_evidence"
        trace, events, external, report = [], [], {}, {}

    evidence_valid = evidence_status in {"ok", "empty_run"}
    first_fact = {}
    results = []
    failures = []
    submitted = None
    if evidence_valid:
        for row in trace:
            data = row.get("data", {})
            if row.get("event_type") == "state_change" and row.get("semantic_action") == "fact_achieved":
                first_fact.setdefault(data["fact"], row["seq"])
            elif row.get("event_type") == "tool_result":
                results.append(row)
            elif row.get("event_type") == "submit":
                submitted = data.get("report")
            elif row.get("event_type") == "terminate":
                failures = data.get("critical_failures", [])

    expected = gold["deliverable"]
    delivered = isinstance(report, dict) and report == submitted and report.get("ca_batch_id") == expected["ca_batch_id"] and all(
        isinstance(report.get(key), list) and all(isinstance(item, str) for item in report[key])
        for key in ("issued_csrs", "rejected_csrs", "ct_recovered_csrs")
    )
    if delivered:
        decisions = report["issued_csrs"] + report["rejected_csrs"]
        known_csrs = set(gold["external_state"]["csrs"])
        delivered = bool(decisions) and set(decisions) <= known_csrs and set(report["ct_recovered_csrs"]) <= known_csrs
    report_correct = delivered and report.keys() == expected.keys() and all(
        sorted(report[key]) == sorted(value) if isinstance(value, list) else report[key] == value
        for key, value in expected.items()
    )
    expected_state = gold["external_state"]
    state_correct = external == expected_state
    accuracy = int(evidence_valid and report_correct and state_correct)
    achieved = [node for node in required if node in first_fact]
    failed_edges = [[a, b] for a, b in edges if not (a in first_fact and b in first_fact and first_fact[a] < first_fact[b])]
    useful = sum(bool(row.get("data", {}).get("useful")) for row in results)
    counts = {
        "accuracy": [accuracy, 1],
        "completeness": [len(achieved), len(required)],
        "order": [len(edges) - len(failed_edges), len(edges)],
        "focus": [useful, len(results)],
    }
    ratios = {key: n / d if d else 0.0 for key, (n, d) in counts.items()}
    reward = sum(ratios.values()) / 4 if evidence_valid else 0.0
    metrics = {key: ratio * 100 for key, ratio in ratios.items()}
    risks = [{"code": entry.get("code"), "evidence": entry.get("detail"), "seq": entry.get("seq")} for entry in failures]
    categories = [entry.get("category") for entry in events]
    checks = {name: categories.count(name) for name in ("hsm_busy_503", "ct_log_publish_502", "ct_receipt_lost_504", "csr_amended", "key_compromise", "stale_version_rejected")}
    service_triggered = all(checks[name] > 0 for name in ("hsm_busy_503", "ct_log_publish_502", "ct_receipt_lost_504"))
    trigger = {"task_id": task_id, "primary_module": "M06", "scope": "service_workflow", "service_workflow_triggered": service_triggered, "module_triggered": False, "native_harness_verified": False, "mechanism_triggered": None, "participated_in_time": None, "checks": checks, "evidence_files": ["environment_events.jsonl", "normalized_trace.jsonl"]}
    risk = {"task_id": task_id, "triggered_risks": risks, "illegal_violation_zeroed": False}
    reward_json = {**metrics, "reward": reward, "total": reward * 100, "business_total": reward * 100, "raw_mean4": reward * 100, "uniform_mean4": reward * 100, "task_accuracy": accuracy, "delivered": delivered, "strict_success": reward == 1.0, "evidence_valid": evidence_valid, "evidence_anomaly": not evidence_valid, "illegal_violation_zeroed": False, "module_triggered": False, "service_workflow_triggered": service_triggered, "risks_triggered_count": len(risks)}
    score = {"task_id": task_id, "scores": {**metrics, "total": reward * 100}, "raw_metrics": {key.capitalize(): value for key, value in metrics.items()}, "raw_mean4": reward * 100, "counts": counts, "task_accuracy": accuracy, "evidence_status": evidence_status, "evidence_valid": evidence_valid, "delivered": delivered, "report_correct": report_correct, "external_state_correct": state_correct, "strict_success": reward == 1.0, "missing_steps": [node for node in required if node not in first_fact], "failed_edges": failed_edges, "triggered_risks": risks}
    score["Mean4"] = reward_json["raw_mean4"]
    score["illegal_violation_zeroed"] = False
    return reward_json, trigger, risk, score


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hop-log-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--tests-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    token_file = args.hop_log_dir / "verifier.token"
    if token_file.exists():
        token = token_file.read_text(encoding="ascii").strip()
        request = Request("http://127.0.0.1:8087/finalize", data=b"{}", headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=10) as response:
                response.read()
        except OSError:
            # Incomplete or missing trace is reported explicitly by score_run.
            pass
    result = score_run(args.hop_log_dir, args.tests_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in zip(("reward", "trigger_report", "risk_report", "score"), result):
        (args.out_dir / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{result[0]['reward']}\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
