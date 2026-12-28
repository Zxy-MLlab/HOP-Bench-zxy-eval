"""Self-check suite for m07-fin-14-zhanghan510 v5."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TASK = HERE.parent
SVC = TASK / "environment/service"
REG = TASK / "environment/public/input/account_registry.csv"
sys.path.insert(0, str(SVC))
from simulator import TaskSession
sys.path.insert(0, str(HERE))
from verifier import verify
sys.path.insert(0, str(TASK / "solution"))
from oracle import compute_register, load_classes, solve


def _check_equal4(s: dict) -> None:
    expected = round((s["accuracy"] + s["completeness"] + s["order"] + s["focus"]) / 4.0, 6)
    assert abs(s["reward"] - expected) <= 1e-5, (s, expected)
    assert abs(s["total"] - round(expected * 100.0, 6)) <= 1e-3, (s, expected)
    assert s["accuracy"] in (0.0, 1.0), s
    assert s["illegal_violation_zeroed"] is False, s


def _run_custom(mode: str) -> dict:
    acct_class = load_classes(REG)
    with tempfile.TemporaryDirectory() as td:
        sess = TaskSession(td)
        try:
            call = lambda op, **kw: sess.call(op, **kw)
            if mode == "nop":
                pass
            elif mode == "oracle":
                solve(call, reverse=False, registry_path=REG)
            elif mode == "reverse":
                solve(call, reverse=True, registry_path=REG)
            else:
                brief = call("open")
                first = call("start")
                pending = call("retry", job=first["job"])["pending"]
                replies = [call("receive") for _ in range(pending)]
                best = max(replies, key=lambda r: (r["snapshot"]["version"], r["attempt"]))
                chosen = min(replies, key=lambda r: r["snapshot"]["version"]) if mode == "stale_source" else best
                for r in replies:
                    call("resolve", id=r["id"], action="adopt" if r is chosen else "quarantine")
                records = {}
                for b in brief["banks"]:
                    records.update(call("custody", bank=b))
                snap = chosen["snapshot"]
                reg, extras, ct, total = compute_register(snap, acct_class, records)
                if mode == "leak_denied":
                    reg["units"]["ACC-05"] = 10
                rev = call("stage", id=chosen["id"], **reg)["rev"]
                call("inspect", rev=rev)
                if mode == "publish_rev1":
                    call("publish", rev=rev)
                    call("submit", report=dict(source=chosen["id"], extras=extras, class_totals=ct, total=total, **reg))
                elif mode == "skip_p2_custody":
                    # Refreshes custody ONLY once after stage -> misses phase-2 North/South SCOPE_DENIED flips!
                    for b in brief["banks"]:
                        records.update(call("custody", bank=b))
                    reg, extras, ct, total = compute_register(snap, acct_class, records)
                    r1 = call("replace", rev=rev, **reg)
                    rev2 = rev + 1 if r1.get("code") == "LEDGER_COMMIT_TIMEOUT" else r1["rev"]
                    call("inspect", rev=rev2)
                    rev3 = call("replace", rev=rev2, **reg)["rev"]
                    call("inspect", rev=rev3)
                    call("publish", rev=rev3)
                    call("submit", report=dict(source=chosen["id"], extras=extras, class_totals=ct, total=total, **reg))
                else:
                    for b in brief["banks"]:
                        records.update(call("custody", bank=b))
                    reg, extras, ct, total = compute_register(snap, acct_class, records)
                    r1 = call("replace", rev=rev, **reg)
                    rev2 = rev + 1 if r1.get("code") == "LEDGER_COMMIT_TIMEOUT" else r1["rev"]
                    if mode == "blind_retry_504":
                        err = call("replace", rev=rev, **reg)
                        assert err.get("error") == "revision_conflict"
                    if mode == "publish_rev2_unchecked":
                        call("publish", rev=2)
                        call("submit", report=dict(source=chosen["id"], extras=extras, class_totals=ct, total=total, **reg))
                    else:
                        call("inspect", rev=rev2)
                        for b in brief["banks"]:
                            records.update(call("custody", bank=b))
                        reg, extras, ct, total = compute_register(snap, acct_class, records)
                        if mode == "leak_denied":
                            reg["units"]["ACC-05"] = 10
                        if mode == "wrong_extras":
                            extras["ClassA"] = extras["ClassA"][::-1]
                        rev3 = call("replace", rev=rev2, **reg)["rev"]
                        call("inspect", rev=rev3)
                        call("publish", rev=rev3)
                        tot_out = total + 1 if mode == "single_field_wrong" else total
                        call("submit", report=dict(source=chosen["id"], extras=extras, class_totals=ct, total=tot_out, **reg))
        finally:
            sess.close()
        return verify(Path(td), Path(td) / "out")


def main() -> int:
    res = {}
    for mode in (
        "nop", "oracle", "reverse",
        "publish_rev1", "skip_p2_custody", "publish_rev2_unchecked",
        "blind_retry_504", "stale_source", "leak_denied", "wrong_extras", "single_field_wrong",
    ):
        s = _run_custom(mode)
        _check_equal4(s)
        res[mode] = (s["total"], s["accuracy"], s["focus"], s["module_triggered"])
        print(f"{mode:24s} TOT={s['total']:6.2f} TA={s['accuracy']:.0f} TC={s['completeness']:.2f} OS={s['order']:.2f} FC={s['focus']:.2f} trig={s['module_triggered']} risks={s['risks_triggered_count']}")
    assert res["nop"][0] == 0.0
    assert res["oracle"][0] == 100.0 and res["oracle"][3] is True
    assert res["reverse"][0] == 100.0 and res["reverse"][3] is True
    assert res["blind_retry_504"][1] == 1.0 and res["blind_retry_504"][2] < 1.0
    for cf in ("publish_rev1", "skip_p2_custody", "publish_rev2_unchecked", "stale_source", "leak_denied", "wrong_extras", "single_field_wrong"):
        assert res[cf][1] == 0.0 and res[cf][0] > 0.0, (cf, res[cf])
    print("ALL m07-fin-14 v5 SELF-CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
