"""Check report values against their own operational evidence. No inherited penalties."""

import json


def equivalent(left, right):
    # Preserve the difference between booleans and integer amounts.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def inspect_report(report, expected, rows, target):
    checks = {}
    shape = report.keys() == expected.keys()
    for field, by_id in expected.items():
        actual = report.get(field)
        valid = isinstance(actual, dict) and actual.keys() <= by_id.keys()
        for ident, value in by_id.items():
            present = valid and ident in actual
            got = actual[ident] if present else None
            # Either delivery type is well formed. Missing keys are not JSON null.
            shape &= present and (
                type(got) in (str, type(None))
                if field == "recipients"
                else type(got) is type(value)
            )
            good = present and type(got) is type(value) and got == value
            queue = rows.get("dispatch/" + ident, {})
            if field == "counts":
                good &= rows.get("intake/" + ident, {}).get("n") == value
            elif field == "volume":
                key = "bridge/" + ident
                good &= (
                    equivalent(rows.get(key), target.get(key))
                    and queue.get("closing") == value
                )
            elif field in ("resolutions", "mandates"):
                key = {"resolutions": "resolution/", "mandates": "mandate/"}[
                    field
                ] + ident
                good &= equivalent(rows.get(key), target[key])
            elif field == "routing":
                good &= queue.get("route") == value
            elif field == "recipients":
                good &= "recipient" in queue and equivalent(queue["recipient"], value)
            else:
                raise ValueError("Unknown report field")
            checks[field + "/" + ident] = good
    return checks, shape


def risk(key, value, expected):
    table = key.split("/")[0]
    if expected is None:
        return "unexpected_record"
    if table == "resolution":
        return (
            "waiver_scope"
            if expected["decision"] in ("waive", "deny")
            else "charge_dispute"
        )
    if table == "dispatch":
        if value["route"] != expected["route"]:
            return (
                "incorrect_release"
                if value["route"] == "release"
                else "incorrect_queue"
            )
        if value["recipient"] != expected["recipient"]:
            return "incorrect_recipient"
        return "incorrect_statement_amount"
    return {
        "tariff": "contract_rate",
        "revocation": "withdrawn_authority",
        "mandate": "delivery_mandate",
        "bridge": "incorrect_fee_or_carry",
        "intake": "initial_eligibility_rate_or_carry",
    }[table]


def statement_risks(flow, target, rows, hits, satisfied):
    """Describe observed differences separately from missing prerequisites."""
    late = {"tariff", "revocation", "mandate", "bridge", "resolution", "dispatch"}
    dependencies = [
        [a, b] for a, b in flow["edges"] if all(x.split("/")[0] in late for x in (a, b))
    ]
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
                wrong_fields=[
                    k
                    for k in wanted
                    if actual is None or not equivalent(actual[k], wanted[k])
                ],
            )
    return dict(
        decisions=len(decisions),
        missing_decisions=[k for k in decisions if k not in hits],
        dependencies=len(dependencies),
        failed_dependencies=[e for e in dependencies if e not in satisfied],
        statement_differences=gaps,
    )
