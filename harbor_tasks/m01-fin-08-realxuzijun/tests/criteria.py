"""Check report values strictly against concrete types and operational records."""

import json


def equivalent(left, right):
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def inspect_report(report, expected, rows, target):
    checks = {}
    shape = isinstance(report, dict) and set(report.keys()) == set(expected.keys())
    for field, by_id in expected.items():
        actual = report.get(field) if isinstance(report, dict) else None
        valid = isinstance(actual, dict) and set(actual.keys()) <= set(by_id.keys())
        if not valid:
            shape = False
        for ident, value in by_id.items():
            present = valid and ident in actual
            got = actual[ident] if present else None
            if field == "recipients":
                typed_ok = present and ((type(got) is str and bool(got)) or got is None)
            elif type(value) is int:
                typed_ok = present and type(got) is int
            elif type(value) is str:
                typed_ok = present and type(got) is str and bool(got)
            else:
                typed_ok = present and type(got) is type(value)
            shape = shape and typed_ok
            good = typed_ok and got == value
            queue = rows.get("dispatch/" + ident, {})
            if field == "counts":
                good = good and rows.get("intake/" + ident, {}).get("n") == value
            elif field == "volume":
                key = "bridge/" + ident
                good = good and equivalent(rows.get(key), target.get(key)) and queue.get("closing") == value
            elif field in ("resolutions", "mandates"):
                key = ("resolution/" if field == "resolutions" else "mandate/") + ident
                good = good and equivalent(rows.get(key), target[key])
            elif field == "routing":
                good = good and queue.get("route") == value
            elif field == "recipients":
                good = good and "recipient" in queue and equivalent(queue["recipient"], value)
            elif field == "reviews":
                key = "review_queue/" + ident
                good = good and equivalent(rows.get(key), target.get(key))
            else:
                raise ValueError("Unknown report field")
            checks[field + "/" + ident] = bool(good)
    return checks, bool(shape)


def risk(key, value, expected):
    table = key.split("/")[0]
    if expected is None:
        return "unexpected_record"
    if value.get("state_etag") != expected.get("state_etag"):
        return "stale_state_etag"
    if table == "resolution":
        return "waiver_scope" if expected["decision"] in ("waive", "deny") else "charge_dispute"
    if table == "dispatch":
        if value["route"] != expected["route"]:
            return "incorrect_release" if value["route"] == "release" else "incorrect_queue"
        if value["recipient"] != expected["recipient"]:
            return "incorrect_recipient"
        return "incorrect_statement_amount"
    return {
        "tariff": "revision_rate",
        "revocation": "withdrawn_authority",
        "mandate": "delivery_mandate",
        "bridge": "incorrect_fee_or_carry",
        "intake": "initial_eligibility_or_carry",
        "review_queue": "derived_review_mismatch",
    }[table]


def statement_risks(flow, target, rows, hits, satisfied):
    late = {"tariff", "revocation", "mandate", "bridge", "resolution", "dispatch", "review_queue"}
    dependencies = [[a, b] for a, b in flow["edges"] if all(x.split("/")[0] in late for x in (a, b))]
    decisions = sorted({b for _, b in dependencies})
    gaps = {}
    for key, wanted in target.items():
        if not key.startswith("dispatch/"):
            continue
        actual = rows.get(key)
        if not equivalent(actual, wanted):
            gaps[key.split("/")[1]] = dict(
                expected=wanted,
                observed=actual,
                wrong_fields=[k for k in wanted if actual is None or not equivalent(actual[k], wanted[k])],
            )
    return dict(
        decisions=len(decisions),
        missing_decisions=[k for k in decisions if k not in hits],
        dependencies=len(dependencies),
        failed_dependencies=[e for e in dependencies if e not in satisfied],
        statement_differences=gaps,
    )
