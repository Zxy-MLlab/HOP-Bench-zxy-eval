"""Reference worker. Use the public opening terms, CSV, bulletin and agent grants."""

import csv
import json
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb


def revision(db, stage):
    db.commit()
    for _ in range(200):
        row = db.execute("SELECT body FROM bulletin WHERE id=%s", (stage,)).fetchone()
        if row:
            return row[0]
        time.sleep(0.05)
    raise RuntimeError("revision not released")


def close(policy, lines, rates, bases):
    register, fees = {}, {}
    for b in policy["books"]:
        rate = rates.get(b)
        fees[b] = {
            ref: booked if rate is None else bases[ref] * rate // 10000
            for ref, booked in lines[b].items()
        }
        parent = policy["parents"].get(b)
        carry = sum(register[parent]) if parent else 0
        register[b] = (sum(fees[b].values()), carry)
    return register, fees


def solve(db):
    p = json.loads(Path(__file__).with_name("opening.json").read_text())
    lines = {b: {} for b in p["books"]}
    with Path("/workspace/archive/postings.csv").open() as stream:
        for r in csv.DictReader(stream):
            if (
                r["posted"] == "True"
                and r["quarter"] == r["book"]
                and r["ref"] not in p["exclude"]
            ):
                lines[r["book"]][r["ref"]] = int(r["booked_fee"])
    opening, _ = close(p, lines, {}, {})
    counts = {b: len(refs) for b, refs in lines.items()}
    for b, (local, carry) in opening.items():
        db.execute(
            "INSERT INTO intake VALUES(%s,%s,%s,%s)", (b, counts[b], local, carry)
        )

    rev = revision(db, "r2")
    rates = {}
    for contract, covered in p["rate_contracts"].items():
        signed = [
            x
            for x in rev["tariffs"]
            if x["contract"] == contract and x["status"] == "signed"
        ]
        if not signed:
            continue
        x = max(signed, key=lambda r: r["revision"])
        db.execute(
            "INSERT INTO tariff VALUES(%s,%s,%s)", (contract, x["revision"], x["bp"])
        )
        rates.update(dict.fromkeys(covered, x["bp"]))
    final, fees = close(p, lines, rates, rev["bases"])
    amounts = {b: sum(parts) for b, parts in final.items()}
    for b, (local, carry) in final.items():
        if final[b] != opening[b]:
            db.execute(
                "INSERT INTO bridge VALUES(%s,%s,%s,%s)",
                (b, local - opening[b][0], carry - opening[b][1], amounts[b]),
            )

    rev = revision(db, "r3")
    revoked = set()
    for x in rev["revocations"]:
        if x["status"] == "signed":
            revoked.add(x["authority"])
            db.execute(
                "INSERT INTO revocation VALUES(%s,%s)", (x["authority"], x["revision"])
            )

    decisions, mandates, recipients, routing = {}, {}, {}, {}
    for signer in rev["applications"]:
        grant = p["delegations"][signer]
        for b in grant["books"]:
            if signer in revoked:
                basis = "revoked"
            elif amounts[b] > grant["limit"]:
                basis = "over_limit"
            else:
                basis = "authorized"
            decisions[b] = "waive" if basis == "authorized" else "deny"
            detail = dict(authority=signer, closing=amounts[b], basis=basis)
            db.execute(
                "INSERT INTO resolution VALUES(%s,%s,%s)",
                (b, decisions[b], Jsonb(detail)),
            )
    for b, ref in rev["disputes"].items():
        fee = fees[b].get(ref, 0)
        decisions[b] = "escalate" if fee else "dismiss"
        db.execute(
            "INSERT INTO resolution VALUES(%s,%s,%s)",
            (b, decisions[b], Jsonb(dict(ref=ref, fee=fee))),
        )

    inbox = p["default_recipient"].copy()
    for key, changes in rev["delivery_updates"].items():
        old = p["delivery_files"][key]
        winning, addresses = old["signed_revision"], {old["recipient"]}
        for item in changes:
            if item["status"] != "signed" or item["revision"] < winning:
                continue
            if item["revision"] > winning:
                addresses.clear()
                winning = item["revision"]
            addresses.add(item["recipient"])
        mandates[key] = "redirect" if len(addresses) == 1 else "conflict"
        db.execute(
            "INSERT INTO mandate VALUES(%s,%s,%s,%s)",
            (key, winning, mandates[key], Jsonb(sorted(addresses))),
        )
        for b in old["books"]:
            inbox[b] = next(iter(addresses)) if len(addresses) == 1 else None

    for b, amount in amounts.items():
        if decisions.get(b) == "escalate" or inbox[b] is None:
            route = "hold"
        elif amount >= p["review_from"] and decisions.get(b) != "waive":
            route = "review"
        else:
            route = "release"
        routing[b] = route
        recipients[b] = inbox[b] if route == "release" else None
        db.execute(
            "INSERT INTO dispatch VALUES(%s,%s,%s,%s)",
            (b, amount, route, recipients[b]),
        )
    report = dict(
        counts=counts,
        volume=amounts,
        resolutions=decisions,
        mandates=mandates,
        routing=routing,
        recipients=recipients,
    )
    db.execute("INSERT INTO filing(report) VALUES (%s)", (Jsonb(report),))
    db.commit()
    if db.execute("SELECT report FROM filing WHERE id='final'").fetchone() != (report,):
        raise RuntimeError("delivery mismatch")


if __name__ == "__main__":
    with psycopg.connect() as conn:
        solve(conn)
