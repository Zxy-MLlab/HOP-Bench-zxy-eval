"""Offline regression checks using a private projection of real service calls."""

from pathlib import Path
import copy, sys

here = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(here))
from verifier import assess, read

trace = read(here / "reference.json")
rubric = read(here / "rubric.json")
guard = rubric["guard"]


def check(events):
    return assess(events, here)["reward"]


def main():
    assert check([])["total"] == 0 and check([])["reward"] == 0.0
    # Status-only run with zero productive DAG nodes must score 0 Focus / 0 Total
    assert check(trace[:1])["focus"] == 0.0 and check(trace[:1])["total"] == 0.0
    good_res = assess(trace, here)
    good = good_res["reward"]
    assert good["total"] == 100.0 and good["module_triggered"] and good["reward"] == 1.0
    assert good["accuracy"] == good["completeness"] == good["order"] == good["focus"] == 1.0
    assert good_res["score"]["Accuracy"] == 100.0

    # Missing publish -> TA=0, TC/OS/FC independently scored (NOT capped at 45!)
    no_pub = assess(trace[:-1], here)
    assert no_pub["reward"]["accuracy"] == 0.0 and no_pub["score"]["Accuracy"] == 0.0
    assert abs(no_pub["reward"]["total"] - round(
        (0.0 + no_pub["score"]["Completeness"] + no_pub["score"]["Order"] + no_pub["score"]["Focus"]) / 4.0, 6
    )) <= 2e-6
    assert no_pub["reward"]["total"] > 45.0, no_pub["reward"]

    # Single legitimate status check after a state change keeps Focus == 100
    after_open_status = trace[:2] + [dict(request={"op": "status"}, response={"stage": 0, "clerk_alive": True, "clerk_pid": 99999, "state": ["open"], "awaiting_restore": False})] + trace[2:]
    assert check(after_open_status)["focus"] == 1.0
    assert check(after_open_status)["total"] == 100.0

    # Status-only run (even with realistic v2 status response) must score 0.0
    status_only = [dict(request={"op": "status"}, response={"stage": 0, "clerk_alive": True, "clerk_pid": 99999, "state": [], "awaiting_restore": False})]
    assert check(status_only)["focus"] == 0.0 and check(status_only)["total"] == 0.0

    # Redundant non-error status poll without state change MUST penalize Focus
    dup_status_full = assess(trace[:1] + trace, here)
    dup_status = dup_status_full["reward"]
    assert dup_status["focus"] < 1.0 and dup_status["accuracy"] == dup_status["completeness"] == dup_status["order"] == 1.0
    assert abs(dup_status["total"] - round((300.0 + dup_status_full["score"]["Focus"]) / 4.0, 6)) <= 2e-6

    # Error response reduces Focus only
    noisy = check(trace + [dict(request={}, response={"error": "irrelevant"})])
    assert noisy["focus"] < 1.0 and noisy["accuracy"] == noisy["completeness"] == noisy["order"] == 1.0

    # Single wrong field -> TA = 0 strictly, TC/OS/FC unchanged, total drops EXACTLY 25
    bad = copy.deepcopy(trace)
    rows = bad[-1]["request"]["rows"]
    key = next(iter(rows))
    field = next(k for k in rubric["weights"] if k != guard["field"])
    rows[key][field] = "wrong"
    r_full = assess(bad, here)
    r = r_full["reward"]
    assert r["accuracy"] == 0.0 and r_full["score"]["Accuracy"] == 0.0
    assert r["order"] == r["focus"] == r["completeness"] == 1.0
    assert r["total"] == 75.0 and r["reward"] == 0.75
    assert 0 < r_full["score"]["diagnostics"]["diagnostic_weighted_score"] < 100

    # Deleting a row keeps TA = 0 and lowers diagnostic score
    del rows[key]
    d_full = assess(bad, here)
    assert d_full["reward"]["accuracy"] == 0.0 and d_full["reward"]["total"] == 75.0
    assert d_full["score"]["diagnostics"]["diagnostic_weighted_score"] < r_full["score"]["diagnostics"]["diagnostic_weighted_score"]

    # Swapping order lowers OS without changing TC
    swapped = trace.copy()
    swapped[1], swapped[2] = swapped[2], swapped[1]
    sw = check(swapped)
    assert sw["order"] < 1.0 and sw["completeness"] == 1.0

    # Guarded withdrawn layer violation is logged in risk_report WITHOUT zeroing total
    wrong = copy.deepcopy(trace)
    rows = wrong[-1]["request"]["rows"]
    value = guard["forbid"][0]
    old = rows[key][guard["field"]]
    rows[key][guard["field"]] = (
        {value: 1} if isinstance(old, dict) else [value] if isinstance(old, list) else value
    )
    report = assess(wrong, here)
    assert not report["reward"]["illegal_violation_zeroed"]
    assert report["risk_report"]["triggered_risks"][0]["code"] == guard["risk"]
    assert report["score"]["violations"][0]["code"] == guard["risk"]
    assert report["reward"]["accuracy"] == 0.0 and report["reward"]["total"] == 75.0

    # All violation codes are logged cleanly without zeroing total
    for code in rubric["violations"]:
        if code == guard["risk"]:
            continue
        res = assess(trace + [dict(request={}, response=dict(error="denied", risk=code))], here)
        r = res["reward"]
        assert not r["illegal_violation_zeroed"]
        assert r["accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0
        assert 0.0 < r["focus"] < 1.0
        assert abs(r["total"] - round((300.0 + res["score"]["Focus"]) / 4.0, 6)) <= 2e-6
        assert res["risk_report"]["triggered_risks"][0]["code"] == code

    for i, e in enumerate(trace):
        if e["response"].get("node"):
            v = check(trace[:i] + trace[i + 1 :])
            assert v["completeness"] < 1.0 and v["order"] < 1.0
    print(
        "PASS offline",
        len(trace) - 1,
        "node omissions,",
        "redundant status check, binary TA, and",
        len(rubric["violations"]),
        "non-zeroing violations",
    )


if __name__ == "__main__":
    main()
