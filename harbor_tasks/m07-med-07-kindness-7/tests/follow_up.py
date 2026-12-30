"""Derive process targets from committed business facts, independently of final accuracy."""

def targets(actual, notices, truth, wf):
    if "authority" not in notices:
        return {}
    z = notices["authority"]
    publication = z["publication"]
    units = publication.get("units") if isinstance(publication, dict) else None
    out = {}
    for unit, pages in z["custody"].items():
        rows = units.get(unit) if isinstance(units, dict) else None
        cases, attest = "cases/" + unit, "attest/" + unit
        out[cases] = out[attest] = None
        if not isinstance(rows, dict) or any(type(v) is not int for v in rows.values()):
            continue
        seen = dict(row for page in pages for row in page)
        difference = {k: seen.get(k, 0) - rows.get(k, 0) for k in seen.keys() | rows.keys()}
        out[cases] = {k: v for k, v in difference.items() if v}
        if publication.get("version") != z["edition"]:
            continue
        valid = [p for p in z["proofs"] if p["unit"] == unit and p["signed"]
                 and p["version"] == z["edition"]]
        proof = max(valid, key=lambda p: p["seq"])
        approved = (proof["status"] == "ACCEPTED" and proof["count"] == len(rows)
                    and proof["control"] == sum(rows.values()))
        out[attest] = dict(physical=sum(seen.values()), reference=proof["ref"],
                           disposition="ACCEPT" if approved else "HOLD")
    return out
