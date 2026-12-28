"""Reference worker deriving solely from public opening terms, CSV, bulletins and agent grants."""

import csv
import json
import math
import time
from collections import defaultdict
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb


def wait_bulletin(db, stage):
    db.commit()
    for _ in range(240):
        row = db.execute("SELECT body FROM bulletin WHERE id=%s", (stage,)).fetchone()
        if row:
            return row[0]
        time.sleep(0.05)
    raise RuntimeError(f"missing bulletin {stage}")


def calc(base, rate):
    return math.ceil(base / rate)


def compute_close(policy, lines, rates, bases):
    reg, fees = {}, {}
    for b in policy["books"]:
        r = rates.get(b)
        fees[b] = {ref: amt if r is None else calc(bases[ref], r) for ref, amt in lines[b].items()}
        par = policy["parents"].get(b)
        carry = sum(reg[par]) if par else 0
        reg[b] = (sum(fees[b].values()), carry)
    return reg, fees


def solve(db):
    p = json.loads(Path(__file__).with_name("opening.json").read_text())
    all_rows = list(csv.DictReader(Path("/workspace/archive/charts.csv").open()))
    stops = {}
    if False:
        for b in p["books"]:
            by_r = defaultdict(list)
            for r in all_rows:
                if r["book"] == b:
                    by_r[int(r["round_no"])].append(r)
            found = next((rn for rn in sorted(by_r) if max(int(x["watermark"]) for x in by_r[rn]) >= 100 and not any(x["pending_flag"] == "True" for x in by_r[rn])), None)
            if found is None:
                raise RuntimeError(f"no valid stop_round for {b}")
            stops[b] = found
    lines = {b: {} for b in p["books"]}
    for r in all_rows:
        b = r["book"]
        if r["verified"] != "True" or r["window"] != b or r["ref"] in p["exclude"]:
            continue
        if False and int(r["round_no"]) > stops[b]:
            continue
        lines[b][r["ref"]] = int(r["booked_amount"])
    opening, _ = compute_close(p, lines, {}, {})
    counts = {b: len(lines[b]) for b in p["books"]}
    for b, (local, carry) in opening.items():
        db.execute("INSERT INTO intake VALUES(%s,%s,%s,%s)", (b, counts[b], local, carry))

    r2 = wait_bulletin(db, "r2")
    def write_period2():
        rates = {}
        for c, cov in p["rate_contracts"].items():
            signed = [x for x in r2['policies'] if x['policy'] == c and x["status"] == "signed"]
            if not signed:
                continue
            x = max(signed, key=lambda z: z["revision"])
            db.execute("INSERT INTO tariff VALUES(%s,%s,%s)", (c, x["revision"], x['pack_div']))
            rates.update(dict.fromkeys(cov, x['pack_div']))
        final, fees = compute_close(p, lines, rates, r2["bases"])
        for b, (local, carry) in final.items():
            if final[b] != opening[b]:
                db.execute("INSERT INTO bridge VALUES(%s,%s,%s,%s)", (b, local - opening[b][0], carry - opening[b][1], local + carry))
        db.commit()
        return final, fees

    try:
        final, fees = write_period2()
    except psycopg.errors.SerializationFailure:
        db.rollback()
        if not False:
            raise
        final, fees = write_period2()

    amounts = {b: sum(v) for b, v in final.items()}
    r3 = wait_bulletin(db, "r3")
    revoked = set()
    for x in r3["revocations"]:
        if x["status"] == "signed":
            revoked.add(x["authority"])
            db.execute("INSERT INTO revocation VALUES(%s,%s)", (x["authority"], x["revision"]))

    decisions, mandates, recipients, routing = {}, {}, {}, {}
    for signer in r3["applications"]:
        g = p["delegations"][signer]
        for b in g["books"]:
            if signer in revoked:
                dec, basis = "deny", "revoked"
            elif amounts[b] > g["limit"]:
                dec, basis = "deny", "over_limit"
            else:
                dec, basis = "waive", "authorized"
            decisions[b] = dec
            db.execute("INSERT INTO resolution VALUES(%s,%s,%s)", (b, dec, Jsonb({"authority": signer, "closing": amounts[b], "basis": basis})))

    held = set()
    for b, ref in r3["disputes"].items():
        fee = fees[b].get(ref, 0)
        dec = "escalate" if fee > 0 else "dismiss"
        if fee > 0:
            held.add(b)
        decisions[b] = dec
        db.execute("INSERT INTO resolution VALUES(%s,%s,%s)", (b, dec, Jsonb({"ref": ref, "fee": fee})))

    dest_map = {}
    for mid, items in r3["delivery_updates"].items():
        bf = p["delivery_files"][mid]
        signed = [{"revision": bf["signed_revision"], "recipient": bf["recipient"]}]
        signed.extend({"revision": x["revision"], "recipient": x["recipient"]} for x in items if x["status"] == "signed")
        win_rev = max(x["revision"] for x in signed)
        addrs = sorted({x["recipient"] for x in signed if x["revision"] == win_rev})
        dec = "conflict" if len(addrs) > 1 else "redirect"
        mandates[mid] = dec
        db.execute("INSERT INTO mandate VALUES(%s,%s,%s,%s)", (mid, win_rev, dec, Jsonb(addrs)))
        for b in bf["books"]:
            if dec == "conflict":
                held.add(b)
            else:
                dest_map[b] = addrs[0]

    for b in p["books"]:
        if b in held:
            rt, rc = "hold", None
        elif amounts[b] >= p["review_from"] and decisions.get(b) != "waive":
            rt, rc = "review", None
        else:
            rt, rc = "release", dest_map.get(b, p["default_recipient"][b])
        routing[b], recipients[b] = rt, rc
        db.execute("INSERT INTO dispatch VALUES(%s,%s,%s,%s)", (b, amounts[b], rt, rc))

    report = {"counts": counts, "volume": amounts, "resolutions": decisions, "mandates": mandates, "routing": routing, "recipients": recipients}
    db.execute("INSERT INTO filing(report) VALUES(%s)", (Jsonb(report),))
    db.commit()


if __name__ == "__main__":
    with psycopg.connect() as conn:
        solve(conn)
