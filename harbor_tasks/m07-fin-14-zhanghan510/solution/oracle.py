"""Reference agent for m07-fin-14-zhanghan510 (v5). Uses only the public hop CLI & /workspace/public/input/account_registry.csv."""
import csv
import json
from pathlib import Path
import subprocess

REGISTRY_PATH = Path("/workspace/public/input/account_registry.csv")


def cli(op, **args):
    cmd = ["hop", op]
    if args:
        cmd.append(json.dumps(args))
    return json.loads(subprocess.check_output(cmd))


def load_classes(path=REGISTRY_PATH):
    with Path(path).open(encoding="utf-8") as f:
        return {row["account_id"]: row["share_class"] for row in csv.DictReader(f)}


def compute_register(snap, acct_class, records):
    ratios = snap["ratios"]
    classes = list(ratios.keys())
    withdrawn = set(snap["withdrawn"])
    held = []
    units = {}
    class_totals = {}
    class_extras = {}

    for cls in classes:
        num, den = ratios[cls]
        raw = {}
        for k in sorted(snap["units"]):
            if k in withdrawn or acct_class[k] != cls:
                continue
            if records[k]["status"] == "SCOPE_DENIED":
                held.append(k)
            else:
                raw[k] = (snap["units"][k] - records[k]["freeze"]) * num
        ctot = sum(raw.values()) // den
        floors = {k: x // den for k, x in raw.items()}
        cex = sorted(raw, key=lambda k: (-(raw[k] % den), k))[:ctot - sum(floors.values())]
        for k, fl in floors.items():
            units[k] = fl + (1 if k in cex else 0)
        class_totals[cls] = ctot
        class_extras[cls] = cex

    total = sum(class_totals.values())
    return dict(units=units, held=sorted(held)), class_extras, class_totals, total


def solve(call, reverse=False, registry_path=REGISTRY_PATH):
    brief = call("open")
    acct_class = load_classes(registry_path)
    first = call("start")
    pending = call("retry", job=first["job"])["pending"]

    banks = brief["banks"]
    records = {}

    def read_custody():
        changed = False
        for bank in (banks[::-1] if reverse else banks):
            res = call("custody", bank=bank)
            for acct, info in res.items():
                if records.get(acct) != info:
                    records[acct] = info
                    changed = True
        return changed

    if reverse:
        read_custody()

    replies = [call("receive") for _ in range(pending)]
    best = max(replies, key=lambda r: (r["snapshot"]["version"], r["attempt"]))
    for r in (replies[::-1] if reverse else replies):
        call("resolve", id=r["id"], action="adopt" if r is best else "quarantine")

    if not reverse:
        read_custody()

    snap = best["snapshot"]
    register, extras, class_totals, total = compute_register(snap, acct_class, records)
    rev = call("stage", id=best["id"], **register)["rev"]
    actual = call("inspect", rev=rev)

    # First post-stage reconciliation (phase 1 custody + legacy stage defects)
    if read_custody():
        register, extras, class_totals, total = compute_register(snap, acct_class, records)
    rres = call("replace", rev=rev, **register)
    rev = (rev + 1) if rres.get("code") == "LEDGER_COMMIT_TIMEOUT" else rres["rev"]
    actual = call("inspect", rev=rev)

    # Second reconciliation (phase 2 custody flips + residual rev=2 cache drift)
    if read_custody():
        register, extras, class_totals, total = compute_register(snap, acct_class, records)
    if any(actual[k] != v for k, v in register.items()):
        rres2 = call("replace", rev=rev, **register)
        rev = (rev + 1) if rres2.get("code") == "LEDGER_COMMIT_TIMEOUT" else rres2["rev"]
        actual = call("inspect", rev=rev)

    assert all(actual[k] == v for k, v in register.items())

    call("publish", rev=rev)
    call(
        "submit",
        report=dict(
            source=best["id"],
            extras=extras,
            class_totals=class_totals,
            total=total,
            **register,
        ),
    )


if __name__ == "__main__":
    solve(cli)
