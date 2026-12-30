def inspect_report(report, expected, rows, target):
    checks = {}
    a = report.get("held_docs")
    tails = [k.split("/")[1] for k in target if k.startswith("disposition/")]
    valid = (
        isinstance(a, list)
        and all(type(x) is str and x in tails for x in a)
        and len(a) == len(set(a))
    )
    shape = report.keys() == expected.keys() and valid
    for tail in tails:
        tag = "disposition/" + tail
        checks["held/" + tail] = (
            valid
            and (tail in a) == (tail in expected["held_docs"])
            and rows.get(tag) == target[tag]
        )
    for k, value in expected.items():
        if k == "held_docs":
            continue
        got = report.get(k)
        shape &= type(got) is type(value)
        good = type(got) is type(value) and got == value
        if k in ("patch_id", "policy_version"):
            ack = "acknowledgement/" + expected["patch_id"]
            good &= (
                rows.get(ack) == target[ack]
                and sum(t.startswith("acknowledgement/") for t in rows) == 1
            )
        if k == "cascade_triggered":
            good &= rows.get("cascade/fleet") == target["cascade/fleet"]
            good &= all(rows.get("disposition/" + t) == target["disposition/" + t] for t in tails)
        checks[k] = good
    return checks, shape


def risk(key, value, expected):
    if key.startswith("disposition/"):
        if key == "disposition/FLT-802":
            return "retracted_hold"
        if key == "disposition/FLT-803":
            return "effective_waiver_ignored"
        return "missed_hold" if expected["held"] else "wrong_hold"
    if key.startswith("acknowledgement/"):
        return "stale_or_unrelated_patch"
    if key.startswith("cascade/"):
        return "incorrect_fleet_review"
    return "wrong_initial_assessment"
