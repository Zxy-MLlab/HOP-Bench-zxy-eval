"""Four equally weighted measures on private service evidence. No score overrides."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import evidence


def load(path):
    return json.loads(path.read_bytes())


def exact(a, b):
    # Equal JSON types and values, including nested numbers, in any object key order.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def graph(events, flow):
    required = set(flow["nodes"])
    first, calls, violations = {}, [], []
    feedback = queried = False
    for seq, event in enumerate(events, 1):
        codes = event.get("risks", [])
        progress = []
        reason = "redundant"
        if codes:
            violations.extend(dict(seq=seq, code=k) for k in dict.fromkeys(codes))
            reason = "violation"
        elif event.get("error"):
            reason = "rejected"
            if event.get("feedback") and not feedback:
                feedback = True
                reason = "recovery_feedback"
        else:
            for node in event["nodes"]:
                if node in required and node not in first:
                    first[node] = seq
                    progress.append(node)
            if progress:
                reason = "required"
                feedback = queried = False
            elif event.get("informative") and feedback and not queried:
                reason = "recovery_status"
                queried = True
        useful = reason in ("required", "recovery_feedback", "recovery_status")
        calls.append(dict(seq=seq, op=event["op"], nodes=progress, useful=useful, reason=reason))
    # In these serialized services reachability equals strict event order.
    chronological = [[i, i+1] for i in range(1, len(calls))]
    return dict(nodes=calls, edges=chronological), first, violations


def assess(flow, rubric, events, hits, delivered, confirmed, corrupt=()):
    trace, first, risks = graph(events, flow)
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[u, v] for u, v in flow["edges"]
              if u not in first or v not in first or first[u] >= first[v]]
    calls = trace["nodes"]
    counts = {
        "Accuracy": [sum(hits.values()), len(hits)],
        "Completeness": [len(first), len(flow["nodes"])],
        "Order": [len(flow["edges"]) - len(failed), len(flow["edges"])],
        "Focus": [sum(c["useful"] for c in calls), len(calls)],
    }
    metrics = {k: 100*n/d if d else 0.0 for k, (n, d) in counts.items()}
    total = sum(metrics.values()) / 4
    raw = {k: round(v, 6) for k, v in metrics.items()}
    signals = {key: all(n in first for n in nodes) for key, nodes in flow["signals"].items()}
    summary = dict(
        **{k.lower(): v for k, v in raw.items()},
        Mean4=round(total, 6), total=round(total, 6), reward=round(total / 100, 6),
        delivered=int(delivered), strict_success=int(confirmed and total == 100 and not corrupt),
        module_triggered=all(signals.values()), illegal_violation_zeroed=False,
        log_corrupted=int(bool(corrupt)),
    )
    return {
        "reward": summary,
        "score": dict(**summary, raw_metrics=raw, counts=counts, execution_graph=trace,
                      field_hits=hits, field_errors=[k for k, v in hits.items() if not v],
                      failed_edges=failed, missing=missing, violations=risks,
                      corrupted_files=list(corrupt)),
        "trigger_report": dict(primary_module=rubric["primary_module"], evidence=signals,
                               module_triggered=summary["module_triggered"],
                               scope="service_workflow", native_harness_verified=False,
                               service_evidence_only=True, delivery_matched=bool(delivered),
                               readback_matched=bool(confirmed)),
        "risk_report": dict(risk_codes=rubric["violations"], violations=risks,
                            illegal_violation_zeroed=False),
    }


def evaluate(log, out, t=ROOT):
    flow, gold, rubric = [load(t / (n + ".json")) for n in ("workflow", "ground_truth", "rubric")]
    errors = []
    try:
        events = evidence.read_events(log, flow)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        errors.append(evidence.TRACE)
        events = []
    _, first, _ = graph(events, flow)
    try:
        hits, delivered, confirmed = evidence.results(log, events, first, gold, exact)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        errors.append(evidence.SAVED)
        hits = {k: False for k in evidence.fields(gold)}
        delivered = confirmed = False
    assert set(hits) == set(evidence.fields(gold)) and hits
    data = assess(flow, rubric, events, hits, delivered, confirmed, errors)
    out.mkdir(exist_ok=True, parents=True)
    for name, item in data.items():
        (out / (name + ".json")).write_text(json.dumps(item, indent=2) + "\n")
    (out / "reward.txt").write_text(str(data["reward"]["reward"]) + "\n")
    return data["reward"]


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--hop-log-dir", "--logs", type=Path, default=Path("/logs/hop"))
    p.add_argument("--out-dir", "--out", type=Path, default=Path("/logs/verifier"))
    args = p.parse_args()
    evaluate(args.hop_log_dir, args.out_dir)
