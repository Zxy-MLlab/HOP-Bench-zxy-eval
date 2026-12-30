"""Derive process targets from committed business facts, independently of final accuracy."""

from criteria import same


def targets(actual, notices, truth, wf):
    target = actual.get("target")
    if "target" not in actual:
        return {}
    out = {}
    for wave in ("1", "2"):
        topic = "wave" + wave
        if topic not in notices:
            continue
        key = "patch/" + wave
        if not isinstance(target, dict) or not target:
            out[key] = None
            continue
        patch = {}
        for zone, observed in notices[topic]["replicas"].items():
            diff = {k: v for k, v in target.items() if k not in observed or not same(v, observed[k])}
            diff.update({role: None for role in observed.keys() - target.keys()})
            if diff:
                patch[zone] = diff
        out[key] = patch
    return out
