"""Reference worker deriving solely from public opening terms, CSV, 5-stage bulletins, ledger_state and agent grants."""

import csv
import json
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb


def current_state(db):
    row = db.execute(
        "SELECT epoch, state_etag, stage, provisional_cleared, final_settled FROM ledger_state WHERE id='current'"
    ).fetchone()
    return {
        "epoch": row[0],
        "state_etag": row[1],
        "stage": row[2],
        "provisional_cleared": row[3],
        "final_settled": row[4],
    }


def wait_bulletin(db, stage):
    db.commit()
    for _ in range(300):
        row = db.execute("SELECT body FROM bulletin WHERE id=%s", (stage,)).fetchone()
        if row:
            return row[0], current_state(db)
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


def resolve_stage(policy, amounts, fees, all_revocs, applications, disputes, all_du):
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
        signed.extend(
            {"revision": x["revision"], "recipient": x["recipient"]}
            for x in items
            if x["status"] == "signed"
        )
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


def derive_review_items(policy, stage, prev_amts, prev_rt, prev_rc, new_amts, new_rt, new_rc, new_dec):
    thresh = policy["material_variance_threshold"]
    items = []
    for b in policy["books"]:
        delta = new_amts[b] - prev_amts[b]
        if new_rt[b] != prev_rt[b]:
            reason = "route_change"
        elif new_rt[b] == "release" and new_rc[b] != prev_rc[b]:
            reason = "recipient_change"
        elif abs(delta) >= thresh:
            reason = "material_variance"
        else:
            continue
        if new_rt[b] == "hold":
            action = "reaffirm_hold"
        elif new_rt[b] == "review":
            action = "escalate_compliance"
        elif new_dec.get(b) == "waive":
            action = "clear_waiver"
        else:
            action = "release_after_recalc"
        items.append((f"{stage}-{b}", b, stage, reason, prev_amts[b], new_amts[b], delta, action))
    return items


def solve(db):
    p = json.loads(Path(__file__).with_name("opening.json").read_text())
    all_rows = list(csv.DictReader(Path("/workspace/archive/invoices.csv").open()))
    lines = {b: {} for b in p["books"]}
    for r in all_rows:
        b = r["book"]
        if r["verified"] != "True" or r["window"] != b or r["ref"] in p["exclude"]:
            continue
        lines[b][r["ref"]] = int(r["booked_amount"])

    # Stage 1 (Epoch 1)
    st1 = current_state(db)
    opening, _ = compute_close(p, lines, {}, {})
    counts = {b: len(lines[b]) for b in p["books"]}
    for b, (local, carry) in opening.items():
        db.execute(
            "INSERT INTO intake VALUES(%s,%s,%s,%s,%s)",
            (b, counts[b], local, carry, st1["state_etag"]),
        )
    db.commit()

    # Stage 2 (Epoch 2 — r2)
    r2, st2 = wait_bulletin(db, "r2")
    etag2 = st2["state_etag"]
    saved_bases = dict(r2["bases"])
    all_rebates = list(r2["rebates"])
    tariffs_cur, rates_cur = {}, {}
    for c, cov in p["rate_contracts"].items():
        signed = [x for x in all_rebates if x["rebate"] == c and x["status"] == "signed"]
        if not signed:
            continue
        x = max(signed, key=lambda z: z["revision"])
        tariffs_cur[c] = (x["revision"], x["bp"])
        db.execute("INSERT INTO tariff VALUES(%s,%s,%s,%s)", (c, x["revision"], x["bp"], etag2))
        rates_cur.update(dict.fromkeys(cov, x["bp"]))
    final_cur, fees_cur = compute_close(p, lines, rates_cur, saved_bases)
    bridges_cur = {}
    for b, (local, carry) in final_cur.items():
        if final_cur[b] != opening[b]:
            bridges_cur[b] = (local - opening[b][0], carry - opening[b][1], local + carry)
            db.execute("INSERT INTO bridge VALUES(%s,%s,%s,%s,%s)", (b, *bridges_cur[b], etag2))
    db.commit()

    # Stage 3 (Epoch 3 — r3)
    r3, st3 = wait_bulletin(db, "r3")
    etag3 = st3["state_etag"]
    applications = list(r3["applications"])
    disputes = dict(r3["disputes"])
    all_revocs = list(r3["revocations"])
    all_du = {mid: list(r3["delivery_updates"].get(mid, [])) for mid in p["delivery_files"]}
    amounts_cur = {b: sum(v) for b, v in final_cur.items()}
    rev_cur, dec_cur, det_cur, _, man_cur, rt_cur, rc_cur = resolve_stage(
        p, amounts_cur, fees_cur, all_revocs, applications, disputes, all_du
    )
    for auth, rev_no in rev_cur.items():
        db.execute("INSERT INTO revocation VALUES(%s,%s,%s)", (auth, rev_no, etag3))
    for b, dec in dec_cur.items():
        db.execute("INSERT INTO resolution VALUES(%s,%s,%s,%s)", (b, dec, Jsonb(det_cur[b]), etag3))
    for mid, (win_rev, dec, addrs) in man_cur.items():
        db.execute("INSERT INTO mandate VALUES(%s,%s,%s,%s,%s)", (mid, win_rev, dec, Jsonb(addrs), etag3))
    for b in p["books"]:
        db.execute("INSERT INTO dispatch VALUES(%s,%s,%s,%s,%s)", (b, amounts_cur[b], rt_cur[b], rc_cur[b], etag3))
    db.commit()

    all_reviews = {}

    # Stage 4 (Epoch 4 — r4) and Stage 5 (Epoch 5 — r5)
    for stage in ("r4", "r5"):
        bul, st = wait_bulletin(db, stage)
        etag = st["state_etag"]
        all_rebates.extend(bul.get("rebates", []))
        all_revocs.extend(bul.get("revocations", []))
        for mid, items in bul.get("delivery_updates", {}).items():
            all_du.setdefault(mid, []).extend(items)

        rates_new = {}
        for c, cov in p["rate_contracts"].items():
            signed = [x for x in all_rebates if x["rebate"] == c and x["status"] == "signed"]
            if not signed:
                continue
            x = max(signed, key=lambda z: z["revision"])
            if tariffs_cur.get(c) != (x["revision"], x["bp"]):
                tariffs_cur[c] = (x["revision"], x["bp"])
                db.execute(
                    "UPDATE tariff SET revision=%s, rate=%s, state_etag=%s WHERE id=%s",
                    (x["revision"], x["bp"], etag, c),
                )
            rates_new.update(dict.fromkeys(cov, x["bp"]))

        final_new, fees_new = compute_close(p, lines, rates_new, saved_bases)
        for b, (local, carry) in final_new.items():
            if final_new[b] != opening[b]:
                tup = (local - opening[b][0], carry - opening[b][1], local + carry)
                if bridges_cur.get(b) != tup:
                    bridges_cur[b] = tup
                    db.execute(
                        "UPDATE bridge SET local_change=%s, carry_change=%s, closing=%s, state_etag=%s WHERE id=%s",
                        (tup[0], tup[1], tup[2], etag, b),
                    )

        amounts_new = {b: sum(v) for b, v in final_new.items()}
        rev_new, dec_new, det_new, mandates_new, man_new, rt_new, rc_new = resolve_stage(
            p, amounts_new, fees_new, all_revocs, applications, disputes, all_du
        )
        for auth, rev_no in rev_new.items():
            if auth not in rev_cur:
                db.execute("INSERT INTO revocation VALUES(%s,%s,%s)", (auth, rev_no, etag))
            elif rev_cur[auth] != rev_no:
                db.execute("UPDATE revocation SET revision=%s, state_etag=%s WHERE id=%s", (rev_no, etag, auth))
        for b, dec in dec_new.items():
            if (dec_cur.get(b), det_cur.get(b)) != (dec, det_new[b]):
                db.execute(
                    "UPDATE resolution SET decision=%s, detail=%s, state_etag=%s WHERE id=%s",
                    (dec, Jsonb(det_new[b]), etag, b),
                )
        for mid, (win_rev, dec, addrs) in man_new.items():
            if man_cur.get(mid) != (win_rev, dec, addrs):
                db.execute(
                    "UPDATE mandate SET revision=%s, decision=%s, recipients=%s, state_etag=%s WHERE id=%s",
                    (win_rev, dec, Jsonb(addrs), etag, mid),
                )
        for b in p["books"]:
            if (amounts_cur[b], rt_cur[b], rc_cur[b]) != (amounts_new[b], rt_new[b], rc_new[b]):
                db.execute(
                    "UPDATE dispatch SET closing=%s, route=%s, recipient=%s, state_etag=%s WHERE id=%s",
                    (amounts_new[b], rt_new[b], rc_new[b], etag, b),
                )

        review_items = derive_review_items(
            p, stage, amounts_cur, rt_cur, rc_cur, amounts_new, rt_new, rc_new, dec_new
        )
        for item in review_items:
            db.execute(
                "INSERT INTO review_queue VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (*item, etag),
            )
            all_reviews[item[0]] = item[7]

        amounts_cur, rev_cur, dec_cur, det_cur, man_cur, rt_cur, rc_cur = (
            amounts_new, rev_new, dec_new, det_new, man_new, rt_new, rc_new
        )
        if stage == "r4":
            db.commit()
        else:
            if not st["final_settled"]:
                raise RuntimeError("Stage 5 final_settled flag not true")
            report = {
                "counts": counts,
                "volume": amounts_cur,
                "resolutions": dec_cur,
                "mandates": mandates_new,
                "routing": rt_cur,
                "recipients": rc_cur,
                "reviews": all_reviews,
            }
            db.execute(
                "INSERT INTO filing(ledger_epoch, state_etag, report) VALUES(%s,%s,%s)",
                (st["epoch"], etag, Jsonb(report)),
            )
            db.commit()


if __name__ == "__main__":
    with psycopg.connect() as conn:
        solve(conn)
