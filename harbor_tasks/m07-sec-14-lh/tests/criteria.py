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
    return json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(b, sort_keys=True, ensure_ascii=False)


def assess(actual, truth):
    expected = truth["actions"]
    checks = {}
    for key, paths in truth["results"].items():
        checks[key] = all(same(get(actual, p), get(expected, p)) for p in paths)
    for name, absent in truth.get("exclude", {}).items():
        checks[name] = checks[name] and all(k not in actual for k in absent)
    actions = {k: same(actual.get(k, MISSING), v) for k, v in expected.items()}
    for p in truth.get("process_only") or []:
        actions[p] = actual.get(p, MISSING) is True
    report = actual.get("file")
    actions["file"] = isinstance(report, dict) and bool(report.keys() & expected["file"].keys())
    return checks, actions


def delivery_errors(actual, truth, filings):
    """Compare whole retained outputs. Extra nested IDs or wrong JSON types cannot hide."""
    expected = truth["actions"]
    process = set(truth.get("process_only") or ["inspect"])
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


def witnessed(key, notices, truth):
    """Verify authority and settled regional replicas before confirmation."""
    cert = truth["actions"]["certify"]
    authority = dict(receipt=cert["receipt"], version=cert["version"], count=1, published=truth["actions"]["publish"]["published"])
    if not same(notices["store"]["authority"], authority):
        return False
    if key == "repair":
        return True
    expected = {region: dict(version=cert["version"], served=authority["published"]) for region in cert["sizes"]}
    return same(notices["replicas"], expected)
