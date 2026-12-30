"""Derive process targets from committed business facts, independently of final accuracy."""

from criteria import same


def targets(actual, notices, truth, wf):
    if "receipts" not in notices or "publish" not in actual:
        return {}
    published = actual["publish"]
    run = notices["r1"]["run"]
    out = {}
    for zone, series in notices["receipts"].items():
        patch, ack = "patch/" + zone, "ack/" + zone
        current = max((r for r in series if r["run"] == run and r["desk"] == zone),
                      key=lambda r: r["step"])
        prefix = zone + "/"
        expected_ids = {k for k in truth["actions"]["publish"] if k.startswith(prefix)}
        rows = {k: v for k, v in published.items() if k.startswith(prefix)} if isinstance(published, dict) else {}
        if rows.keys() != expected_ids or any(not isinstance(r, list) or len(r) != 4 for r in rows.values()):
            if patch in wf["nodes"]:
                out[patch] = None
            out[ack] = None
            continue
        if patch in wf["nodes"]:
            diff = {k: v for k, v in rows.items() if not same(v, current["lines"].get(k))}
            if diff:
                out[patch] = diff
            else:
                wf["nodes"].remove(patch)
                wf["edges"] = [e for e in wf["edges"] if patch not in e]
                wf["edges"].append(["publish", ack])
        out[ack] = dict(run=run, step=current["step"] + int(patch in actual))
    return out
