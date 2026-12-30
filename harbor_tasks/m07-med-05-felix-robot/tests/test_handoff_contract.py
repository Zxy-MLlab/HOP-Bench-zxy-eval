"""Controlled business-state regression; not a real-model experiment."""
import json
from self_check import _load, run_case, _run_golden
sim, verifier = _load()

def trial(change):
    def solve(session, workspace):
        _run_golden(session, workspace)
        path = workspace / "coldchain_handoff.json"
        handoff = json.loads(path.read_text())
        change(handoff)
        path.write_text(json.dumps(handoff))
    return run_case(sim, verifier, solve)

good = trial(lambda h: None)["reward"]
assert good["accuracy"] == good["reward"] == 1
def alternative(h):
    h["task_id"] = "IIS-COLD-2026Q4-05"
    h["discarded_tokens"].reverse()
    h["vxu_pushed"].reverse()
assert trial(alternative)["reward"] == good
for mutate in (
    lambda h: h.update(task_id="wrong-job"),
    lambda h: h["discarded_tokens"].pop(),
    lambda h: h["discarded_tokens"].append("invented"),
    lambda h: h["vxu_pushed"].pop(),
    lambda h: h["vxu_pushed"].append(h["vxu_pushed"][0]),
    lambda h: h.update(discarded_tokens="not-an-array"),
):
    r = trial(mutate)["reward"]
    assert r["accuracy"] == 0
    assert all(r[k] == good[k] for k in ("completeness", "order", "focus"))
    assert r["reward"] == 0.75 and not r["illegal_violation_zeroed"]
print("PASS public job ID, unordered equivalent archives, 6 isolated wrong-field cases; TA=0 with unchanged TC/OS/FC")
