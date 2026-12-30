"""Real ledger regressions for the three-period conversion close."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
TASK = HERE.parent
REG = TASK / "environment/public/input/account_registry.csv"
sys.path[:0] = [str(HERE), str(TASK / "environment/service"), str(TASK / "solution")]
from simulator import TaskSession
from verifier import verify
from oracle import solve, compute_register, load_classes, load_banks

GROUPS = ("baseline", "stress", "counterfactual")
PROOF_ERRORS = ("wrong_marginal", "wrong_suspense", "wrong_forced", "boolean_balance", "wrong_carry")
HISTORY_ERRORS = ("suboptimal_first", "suboptimal_second")
ALLOCATION_ERRORS = ("ignore_protection", "no_rollover", "wrong_units", "leak_denied")
STRESS_CASES = (
    "nop", "numbered", "selective_custody", "early_publish", "skip_period",
    "unseen_head", "stale_writer", "missing_report", "stale_mandate_retry",
    "recover_unchecked", "recover_imbalance", "recover_excess_turnover", "blind_retry_504",
    *HISTORY_ERRORS, *PROOF_ERRORS, *ALLOCATION_ERRORS,
)


def move(register, from_id, to_id):
    register["units"][from_id] -= 1
    register["units"][to_id] += 1


def exercise(call, mode):
    brief = call("open")
    job = call("start")["job"]
    replies = [call("receive") for _ in range(call("retry", job=job)["pending"])]
    source = max(replies, key=lambda r: (r["snapshot"]["version"], r["attempt"]))
    for msg in replies:
        call("resolve", id=msg["id"], action="adopt" if msg == source else "quarantine")
    records, ledger, head = {}, None, None
    for period in range(1, 4):
        mandate = call("mandate")
        assert mandate["revision"] == period
        banks = brief["banks"]
        if mode == "selective_custody":
            banks = [banks, ["West"], ["North", "South"]][period - 1]
        for bank in banks:
            records.update(call("custody", bank=bank))
        if period == 3 and mode == "ignore_protection":
            ledger["credits"] += 100
        if period == 3 and mode == "no_rollover":
            ledger["credits"] = 0
        register, extras, totals, total, proof, ledger = compute_register(
            source["snapshot"], load_classes(REG), records, load_banks(REG), mandate, ledger)
        expected = (1190, 1421, 1245)[period - 1]
        if period == 3 and mode in ("ignore_protection", "no_rollover"):
            expected = 1353 if mode == "ignore_protection" else 1231
        assert proof["retained_ticks"] == expected
        # In the two history cases the subsequent plan and report are the
        # correct reference values. Only the actual ledger exposes the error.
        if mode == "suboptimal_first" and period == 1:
            move(register, "ACC-22", "ACC-10")
        if mode == "suboptimal_second" and period == 2:
            move(register, "ACC-10", "ACC-04")
            move(register, "ACC-12", "ACC-18")
        if mode == "wrong_units" and period == 3:
            move(register, "ACC-10", "ACC-22")
        if mode == "leak_denied" and period == 3:
            register["units"]["ACC-15"] = 1
        if period == 1:
            reply = call("stage", id=source["id"], mandate_revision=period, **register)
            if mode == "early_publish":
                assert call("publish", rev=reply["rev"]) == {"error": "accruals_pending"}
                return
            if mode == "recover_unchecked":
                assert call("accrue", rev=reply["rev"]) == {"error": "inspect_before_accrual"}
        else:
            if mode == "skip_period":
                assert call("accrue", rev=head) == {"error": "current_period_unwritten"}
                return
            if mode == "stale_mandate_retry" and period == 2:
                assert call("replace", rev=head, mandate_revision=1, **register) == {"error": "stale_mandate"}
            reply = call("replace", rev=head, mandate_revision=period, **register)
            if mode == "blind_retry_504" and reply.get("code") == "LEDGER_COMMIT_TIMEOUT":
                assert call("replace", rev=head, mandate_revision=period, **register) == {"error": "revision_conflict"}
        if period == 3 and mode in ("unseen_head", "stale_writer"):
            writer = call("inspect", rev=reply["rev"])
            assert writer["rev"] != writer["current_rev"]
            head = writer["rev"] if mode == "stale_writer" else writer["current_rev"]
            break
        if mode == "numbered" and reply.get("rev"):
            actual = call("inspect", rev=reply["rev"])
            if actual["rev"] != actual["current_rev"]:
                actual = call("inspect", rev=actual["current_rev"])
        else:
            actual = call("inspect", rev="latest")
        head = actual["rev"]
        if period == 1 and mode == "recover_imbalance":
            assert call("accrue", rev=head) == {"error": "unbalanced_register"}
        if period == 2 and mode == "recover_excess_turnover":
            # The period-two optimum without protection releases two new awards.
            loose = deepcopy(register)
            move(loose, "ACC-10", "ACC-19")
            move(loose, "ACC-15", "ACC-18")
            call("replace", rev=head, mandate_revision=period, **loose)
            actual = call("inspect", rev="latest")
            head = actual["rev"]
            assert call("accrue", rev=head) == {"error": "turnover_exceeded"}
        if any(actual[k] != v for k, v in register.items()):
            reply = call("replace", rev=head, mandate_revision=period, **register)
            checked = call("inspect", rev=reply["rev"] if mode == "numbered" else "latest")
            assert all(checked[k] == v for k, v in register.items())
            head = checked["rev"]
        if period < 3:
            assert call("accrue", rev=head)["accrued"] == period
    assert call("publish", rev=head)["published"]
    if mode == "missing_report":
        return
    if mode == "wrong_marginal":
        proof["banks"]["West"]["gain_ticks"] = 0
    if mode == "wrong_suspense":
        income = proof["income_mills"]
        income["payable"].update(income["suspense"])
        income["suspense"].clear()
    if mode == "wrong_forced":
        proof["turnover"][-1]["forced"] = []
    if mode == "boolean_balance":
        proof["turnover"][-1]["balance"] = False
    if mode == "wrong_carry":
        proof["turnover"][1]["balance"] = 0
    call("submit", report=dict(source=source["id"], extras=extras, class_totals=totals,
                               total=total, allocation_proof=proof, **register))


def _run_custom(mode, group="stress"):
    config = json.loads((HERE / "native_trigger_spec.json").read_text())["l4_causal_controls"][group]
    with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, config["env_overrides"]):
        root = Path(td)
        sess = TaskSession(root)
        try:
            if mode in ("oracle", "reverse"):
                solve(sess.call, reverse=mode == "reverse", registry_path=REG)
            elif mode != "nop":
                exercise(sess.call, mode)
        finally:
            sess.close()
        out = root / "out"
        score = verify(root, out)
        report = json.loads((out / "verifier_report.json").read_text())
        reward = json.loads((out / "reward.json").read_text())
        assert reward == report["scores"] and report["drift_enabled"] == (group != "baseline")
        assert set(reward) == {"reward", "task_accuracy", "completeness", "order", "focus"}
        assert float((out / "reward.txt").read_text()) == reward["reward"]
        assert abs(sum(v for k, v in reward.items() if k != "reward") / 4 - reward["reward"]) <= 1e-6
        assert score["accuracy"] in (0, 1) and not score["illegal_violation_zeroed"]
        assert not score["module_triggered"] and not score["native_harness_verified"]
        diag = report["diagnostics"]
        if mode in ("oracle", "reverse", "numbered", "selective_custody"):
            assert score["total"] == 100 and diag["accrual_checks"] == [True, True], score
            assert score["service_workflow_triggered"] == (group != "baseline")
            reads = [r["result"] for r in map(json.loads, (root / "raw_trace.jsonl").read_text().splitlines())
                     if r["op"] == "inspect"]
            assert all(("review" in r) == (group == "counterfactual") for r in reads)
        elif mode in HISTORY_ERRORS:
            assert diag["deliverable_exact"] and diag["external_state_exact"] and diag["revision_verified"]
            assert not diag["history_verified"] and not diag["accrual_checks"][HISTORY_ERRORS.index(mode)]
            assert score["total"] == 75 and not score["accuracy"]
        elif mode in PROOF_ERRORS + ALLOCATION_ERRORS:
            assert score["total"] == 75 and not score["accuracy"]
            if mode in PROOF_ERRORS:
                assert diag["external_state_exact"] and not all(diag["allocation_proof_matches"].values())
        elif mode.startswith("recover_") or mode in ("stale_mandate_retry", "blind_retry_504"):
            assert score["accuracy"] == 1 and score["focus"] < 1, score
        else:
            assert not score["accuracy"]
        return score


def check_tie():
    cls = {"a": "A", "b": "A", "c": "B", "d": "B", "e": "B"}
    snap = {"ratios": {"B": [1, 2], "A": [1, 2]}, "withdrawn": [],
            "units": {"e": 2, "d": 1, "c": 1, "b": 1, "a": 1}}
    rows = {k: {"status": "OK", "freeze": 0} for k in cls}
    banks = {"a": "X", "b": "Y", "c": "X", "d": "Y", "e": "X"}
    mandate = {"revision": 1, "extra_caps": {"X": 1, "Y": 1}, "credit_grant": 0,
               "distribution_mills": {"A": 2, "B": 3}}
    register, extras, _, _, proof, ledger = compute_register(snap, cls, rows, banks, mandate)
    assert extras == {"A": ["a"], "B": ["d"]} and register["units"]["e"] == 1
    assert proof["retained_ticks"] == 2 and ledger["earned"] == {"a": 2, "d": 3}


def main():
    check_tie()
    for group in GROUPS:
        for mode in ("oracle", "reverse", "numbered", "selective_custody"):
            print(group, mode, _run_custom(mode, group)["total"])
    for mode in STRESS_CASES:
        print("stress", mode, _run_custom(mode)["total"])
    print("All three-period settlement checks passed")


if __name__ == "__main__":
    main()
