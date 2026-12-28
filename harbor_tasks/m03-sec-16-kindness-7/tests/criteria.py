"""Resolve signed result components separately from the business actions."""

import json

MISSING = object()


def get(data, path):
    for x in path:
        if not isinstance(data, dict):
            return MISSING
        data = data.get(x, MISSING)
    return data


def same(a, b):
    if a is MISSING or b is MISSING:
        return False
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def canonical(actual):
    # Only the two distribution lists are sets. A duplicate, an invalid
    # element or a reordered pair of findings must still be detected.
    normalized=actual.copy()
    for name, value in actual.items():
        field="groups" if name.startswith("notice/") else "notices" if name.startswith("review/") else None
        if field and isinstance(value,dict):
            members=value.get(field)
            if isinstance(members,list) and all(isinstance(x,str) for x in members):
                normalized[name]={**value,field:sorted(members)}
    return normalized


def assess(actual, truth):
    actual=canonical(actual)
    expected = truth["actions"]
    checks = {}
    for key, paths in truth["results"].items():
        checks[key] = all(same(get(actual, p), get(expected, p)) for p in paths)
    for name, absent in truth.get("exclude", {}).items():
        checks[name] = checks[name] and all(k not in actual for k in absent)
    actions = {k: same(actual.get(k, MISSING), v) for k, v in expected.items()}
    # Filing measures actual transmission. Its contents are scored as a result.
    report = actual.get("file")
    actions["file"] = isinstance(report, dict) and bool(report.keys() & expected["file"].keys())
    return checks, actions


def delivery_errors(actual, truth, filings):
    """Compare whole retained outputs. Extra nested IDs cannot hide in a matching subset."""
    expected = truth["actions"]
    actual=canonical(actual)
    process = set(truth["process_only"])
    errors = []
    if filings != 1:
        errors.append({"reason": "filing count", "actual": filings})
    for key in sorted((expected.keys() | actual.keys()) - process):
        if key not in expected:
            errors.append({"reason": "unexpected deliverable", "key": key})
        elif key not in actual:
            errors.append({"reason": "missing deliverable", "key": key})
        elif not same(actual[key], expected[key]):
            errors.append({"reason": "incorrect deliverable", "key": key})
    return errors
