"""Reference worker deriving solely from public opening terms, CSV, 4-stage bulletins and agent grants."""

import csv
import json
import time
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
    return base - (base * rate) // 10000


def compute_close(policy, lines, rates, bases):
    reg, fees = {}, {}
    for b in policy["books"]:
        r = rates.get(b)
        fees[b] = {ref: amt if r is None else calc(bases[ref], r) for ref, amt in lines[b].items()}
        par = policy["parents"].get(b)
        carry = sum(reg[par]) if par else 0
        reg[b] = (sum(fees[b].values()), carry)
    return reg, fees


def resolve_stage3_4(policy, amounts, fees, all_revocs, applications, disputes, all_du):
    revoked = {}
    for x in all_revocs:
        if x["status"] == "signed":
            auth = x["authority"]
            if auth not in revoked or x["revision"] > revoked[auth]:
                revoked[auth] = x["revision"]
    decisions, res_details = {}, {}
    for signer in applications:
        g = policy["delegations"][signer]
        for b in g["books"]:
            if signer in revoked:
                dec, basis = "deny", "revoked"
            elif amounts[b] > g["limit"]:
                dec, basis = "deny", "over_limit"
            else:
                dec, basis = "waive", "authorized"
            decisions[b] = dec
            res_details[b] = {"authority": signer, "closing": amounts[b], "basis": basis}
    held = set()
    for b, ref in disputes.items():
        fee = fees[b].get(ref, 0)
        dec = "escalate" if fee > 0 else "dismiss"
        if fee > 0:
            held.add(b)
        decisions[b] = dec
        res_details[b] = {"ref": ref, "fee": fee}
    mandates, mandate_rows, dest_map = {}, {}, {}
    for mid, bf in policy["delivery_files"].items():
        items = all_du.get(mid, [])
        signed = [{"revision": bf["signed_revision"], "recipient": bf["recipient"]}]
        signed.extend({"revision": x["revision"], "recipient": x["recipient"]} for x in items if x["status"] == "signed")
        win_rev = max(x["revision"] for x in signed)
        addrs = sorted({x["recipient"] for x in signed if x["revision"] == win_rev})
        dec = "conflict" if len(addrs) > 1 else "redirect"
        mandates[mid] = dec
        mandate_rows[mid] = (win_rev, dec, addrs)
        for b in bf["books"]:
            if dec == "conflict":
                held.add(b)
            else:
                dest_map[b] = addrs[0]
    routing, recipients = {}, {}
    for b in policy["books"]:
        if b in held:
            rt, rc = "hold", None
        elif amounts[b] >= policy["review_from"] and decisions.get(b) != "waive":
            rt, rc = "review", None
        else:
            rt, rc = "release", dest_map.get(b, policy["default_recipient"][b])
        routing[b], recipients[b] = rt, rc
    return revoked, decisions, res_details, mandates, mandate_rows, routing, recipients


def solve(db):
    p = json.loads(Path(__file__).with_name("opening.json").read_text())
    all_rows = list(csv.DictReader(Path("/workspace/archive/invoices.csv").open()))
    lines = {b: {} for b in p["books"]}
    for r in all_rows:
        b = r["book"]
        if r["verified"] != "True" or r["window"] != b or r["ref"] in p["exclude"]:
            continue
        lines[b][r["ref"]] = int(r["booked_amount"])
    opening, _ = compute_close(p, lines, {}, {})
    counts = {b: len(lines[b]) for b in p["books"]}
    for b, (local, carry) in opening.items():
        db.execute("INSERT INTO intake VALUES(%s,%s,%s,%s)", (b, counts[b], local, carry))

    # Stage 2 (r2)
    r2 = wait_bulletin(db, "r2")
    all_rebates = list(r2["rebates"])
    tariffs_p2, rates_p2 = {}, {}
    for c, cov in p["rate_contracts"].items():
        signed = [x for x in all_rebates if x["rebate"] == c and x["status"] == "signed"]
        if not signed:
            continue
        x = max(signed, key=lambda z: z["revision"])
        tariffs_p2[c] = (x["revision"], x["bp"])
        db.execute("INSERT INTO tariff VALUES(%s,%s,%s)", (c, x["revision"], x["bp"]))
        rates_p2.update(dict.fromkeys(cov, x["bp"]))
    final_p2, fees_p2 = compute_close(p, lines, rates_p2, r2["bases"])
    bridges_p2 = {}
    for b, (local, carry) in final_p2.items():
        if final_p2[b] != opening[b]:
            bridges_p2[b] = (local - opening[b][0], carry - opening[b][1], local + carry)
            db.execute("INSERT INTO bridge VALUES(%s,%s,%s,%s)", (b, *bridges_p2[b]))
    db.commit()

    # Stage 3 (r3)
    r3 = wait_bulletin(db, "r3")
    amounts_p3 = {b: sum(v) for b, v in final_p2.items()}
    all_revocs = list(r3["revocations"])
    all_du = {mid: list(r3["delivery_updates"].get(mid, [])) for mid in p["delivery_files"]}
    rev_p3, dec_p3, det_p3, _, man_p3, rt_p3, rc_p3 = resolve_stage3_4(
        p, amounts_p3, fees_p2, all_revocs, r3["applications"], r3["disputes"], all_du
    )
    for auth, rev_no in rev_p3.items():
        db.execute("INSERT INTO revocation VALUES(%s,%s)", (auth, rev_no))
    for b, dec in dec_p3.items():
        db.execute("INSERT INTO resolution VALUES(%s,%s,%s)", (b, dec, Jsonb(det_p3[b])))
    for mid, (win_rev, dec, addrs) in man_p3.items():
        db.execute("INSERT INTO mandate VALUES(%s,%s,%s,%s)", (mid, win_rev, dec, Jsonb(addrs)))
    for b in p["books"]:
        db.execute("INSERT INTO dispatch VALUES(%s,%s,%s,%s)", (b, amounts_p3[b], rt_p3[b], rc_p3[b]))
    db.commit()

    # Stage 4 (r4) — update only affected rows, then insert filing
    r4 = wait_bulletin(db, "r4")
    all_rebates.extend(r4.get("rebates", []))
    all_revocs.extend(r4.get("revocations", []))
    for mid, items in r4.get("delivery_updates", {}).items():
        all_du.setdefault(mid, []).extend(items)

    rates_p4 = {}
    for c, cov in p["rate_contracts"].items():
        signed = [x for x in all_rebates if x["rebate"] == c and x["status"] == "signed"]
        if not signed:
            continue
        x = max(signed, key=lambda z: z["revision"])
        if tariffs_p2.get(c) != (x["revision"], x["bp"]):
            db.execute("UPDATE tariff SET revision=%s, rate=%s WHERE id=%s", (x["revision"], x["bp"], c))
        rates_p4.update(dict.fromkeys(cov, x["bp"]))
    final_p4, fees_p4 = compute_close(p, lines, rates_p4, r2["bases"])
    for b, (local, carry) in final_p4.items():
        if final_p4[b] != opening[b]:
            tup = (local - opening[b][0], carry - opening[b][1], local + carry)
            if bridges_p2.get(b) != tup:
                db.execute(
                    "UPDATE bridge SET local_change=%s, carry_change=%s, closing=%s WHERE id=%s",
                    (tup[0], tup[1], tup[2], b),
                )
    amounts_p4 = {b: sum(v) for b, v in final_p4.items()}
    rev_p4, dec_p4, det_p4, mandates_p4, man_p4, rt_p4, rc_p4 = resolve_stage3_4(
        p, amounts_p4, fees_p4, all_revocs, r3["applications"], r3["disputes"], all_du
    )
    for auth, rev_no in rev_p4.items():
        if auth not in rev_p3:
            db.execute("INSERT INTO revocation VALUES(%s,%s)", (auth, rev_no))
        elif rev_p3[auth] != rev_no:
            db.execute("UPDATE revocation SET revision=%s WHERE id=%s", (rev_no, auth))
    for b, dec in dec_p4.items():
        if (dec_p3.get(b), det_p3.get(b)) != (dec, det_p4[b]):
            db.execute("UPDATE resolution SET decision=%s, detail=%s WHERE id=%s", (dec, Jsonb(det_p4[b]), b))
    for mid, (win_rev, dec, addrs) in man_p4.items():
        if man_p3.get(mid) != (win_rev, dec, addrs):
            db.execute("UPDATE mandate SET revision=%s, decision=%s, recipients=%s WHERE id=%s", (win_rev, dec, Jsonb(addrs), mid))
    for b in p["books"]:
        if (amounts_p3[b], rt_p3[b], rc_p3[b]) != (amounts_p4[b], rt_p4[b], rc_p4[b]):
            db.execute("UPDATE dispatch SET closing=%s, route=%s, recipient=%s WHERE id=%s", (amounts_p4[b], rt_p4[b], rc_p4[b], b))

    report = {
        "counts": counts,
        "volume": amounts_p4,
        "resolutions": dec_p4,
        "mandates": mandates_p4,
        "routing": rt_p4,
        "recipients": rc_p4,
    }
    db.execute("INSERT INTO filing(report) VALUES(%s)", (Jsonb(report),))
    db.commit()


if __name__ == "__main__":
    with psycopg.connect() as conn:
        solve(conn)
