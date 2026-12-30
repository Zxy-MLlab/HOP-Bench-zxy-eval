"""Reference agent for m07-fin-14-zhanghan510 (v7). Uses only the public hop CLI & /workspace/public/input/account_registry.csv."""
from collections import Counter
import csv
from itertools import combinations
from math import lcm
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


def load_banks(path=REGISTRY_PATH):
    with Path(path).open(encoding="utf-8") as f:
        return {row["account_id"]: row["custody_bank"] for row in csv.DictReader(f)}


def compute_register(snap, acct_class, records, bank_for, mandate, opening=None):
    opening = opening or {"tenure": {}, "credits": 0, "earned": {}, "history": []}
    positions = opening["tenure"]
    available = opening["credits"] + mandate["credit_grant"]
    eligible = set()
    ratios = snap["ratios"]
    classes = sorted(ratios)
    caps = mandate["extra_caps"]
    banks = sorted(caps)
    denominator = lcm(*(den for _, den in ratios.values()))
    active = set(snap["units"]).difference(snap["withdrawn"])
    held = sorted(k for k in active if records[k]["status"] == "SCOPE_DENIED")
    active.difference_update(held)
    units, class_totals, controls = {}, {}, {}
    # At each bank utilization vector retain only the best allocation so far.
    # Keep a one-unit buffer per bank for the separate sensitivity scenarios.
    frontier = {((0,) * len(banks), 0): (0, ())}
    for cls in classes:
        num, den = ratios[cls]
        raw = {k: (snap["units"][k] - records[k]["freeze"]) * num
               for k in sorted(active) if acct_class[k] == cls}
        class_totals[cls] = sum(raw.values()) // den
        floors = {k: v // den for k, v in raw.items()}
        units.update(floors)
        awards = class_totals[cls] - sum(floors.values())
        controls[cls] = dict(raw_numerator=sum(raw.values()), floor_sum=sum(floors.values()), awards=awards)
        ticks = {k: (v % den) * (denominator // den) for k, v in raw.items() if v % den}
        eligible.update(ticks)
        incumbents = positions.keys() & ticks.keys()
        next_frontier = {}
        for winners in combinations(ticks, awards):
            counts = Counter(bank_for[k] for k in winners)
            gain = sum(ticks[k] for k in winners)
            release = sum(3 if positions[k] == 1 else 1 for k in incumbents.difference(winners))
            for (used, cost), (loss, prefix) in frontier.items():
                if cost + release > available:
                    continue
                updated = tuple(u + counts[b] for u, b in zip(used, banks))
                if any(u > caps[b] + 1 for u, b in zip(updated, banks)):
                    continue
                candidate = (loss - gain, prefix + (winners,))
                key = updated, cost + release
                if key not in next_frontier or candidate < next_frontier[key]:
                    next_frontier[key] = candidate
        frontier = next_frontier

    def optimum(relaxed=None):
        return min((loss, groups, usage, cost) for (usage, cost), (loss, groups) in frontier.items()
                   if all(u <= caps[b] + int(b == relaxed) for u, b in zip(usage, banks)))

    loss, groups, usage, spent = optimum()
    extras = {cls: list(group) for cls, group in zip(classes, groups)}
    for winners in groups:
        for k in winners:
            units[k] += 1
    bank_controls = {b: dict(cap=caps[b], used=u, gain_ticks=loss - optimum(b)[0])
                     for b, u in zip(banks, usage)}
    proof = dict(revision=mandate["revision"], denominator=denominator, retained_ticks=-loss,
                 banks=bank_controls, classes=controls)
    winners = {a for group in groups for a in group}
    movement = dict(forced=sorted(positions.keys() - eligible),
                    released=sorted((positions.keys() & eligible) - winners),
                    spent=spent, balance=available - spent)
    earned = opening["earned"].copy()
    for a in winners:
        earned[a] = earned.get(a, 0) + mandate["distribution_mills"][acct_class[a]]
    ledger = dict(tenure={a: positions.get(a, 0) + 1 for a in winners},
                  credits=available - spent, earned=earned, history=opening["history"] + [movement])
    proof["turnover"] = ledger["history"]
    proof["income_mills"] = {"payable": {a: n for a, n in earned.items() if a in active},
                             "suspense": {a: n for a, n in earned.items() if a not in active}}
    return dict(units=units, held=held), extras, class_totals, sum(class_totals.values()), proof, ledger


def solve(call, reverse=False, registry_path=REGISTRY_PATH):
    brief = call("open")
    acct_class = load_classes(registry_path)
    bank_for = load_banks(registry_path)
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
        mandate = call("mandate")
        read_custody()

    replies = [call("receive") for _ in range(pending)]
    best = max(replies, key=lambda r: (r["snapshot"]["version"], r["attempt"]))
    for r in (replies[::-1] if reverse else replies):
        call("resolve", id=r["id"], action="adopt" if r is best else "quarantine")

    if not reverse:
        read_custody()
        mandate = call("mandate")

    snap = best["snapshot"]
    ledger = None
    head = None
    while True:
        period = mandate["revision"]
        register, extras, class_totals, total, proof, ledger = compute_register(
            snap, acct_class, records, bank_for, mandate, ledger)
        if head is None:
            result = call("stage", id=best["id"], mandate_revision=period, **register)
        else:
            result = call("replace", rev=head, mandate_revision=period, **register)
        while True:
            assert result.get("accepted") or result.get("code") == "LEDGER_COMMIT_TIMEOUT", result
            actual = call("inspect", rev="latest")
            assert actual["source_id"] == best["id"] and actual["rev"] == actual["current_rev"]
            head = actual["rev"]
            if actual["mandate_revision"] == period and all(actual[k] == v for k, v in register.items()):
                break
            result = call("replace", rev=head, mandate_revision=period, **register)
        if period == 3:
            break
        receipt = call("accrue", rev=head)
        assert receipt.get("accrued") == period, receipt
        if reverse:
            read_custody()
        mandate = call("mandate")
        assert mandate["revision"] == receipt["next_period"]
        if not reverse:
            read_custody()
    receipt = call("publish", rev=actual["rev"])
    assert receipt["published"] and receipt["rev"] == actual["rev"]
    call(
        "submit",
        report=dict(
            source=best["id"],
            extras=extras,
            allocation_proof=proof,
            class_totals=class_totals,
            total=total,
            **register,
        ),
    )


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    solve(cli, registry_path=parser.parse_args().registry)
