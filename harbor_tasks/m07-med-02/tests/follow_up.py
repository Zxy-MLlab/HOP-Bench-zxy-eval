"""Derive process targets from committed business facts, independently of final accuracy."""

from collections import Counter


def targets(actual, notices, truth, wf):
    if "authority" not in notices:
        return {}
    z = notices["authority"]
    decisions = z["primary"]["decisions"]
    if not isinstance(decisions, dict):
        return dict.fromkeys(("certify", "settle/east", "settle/west", "exceptions"))
    received = z["received"]
    out = {"certify": {k: decisions.get(k) for k in decisions.keys() | received.keys()
                       if k not in decisions or k not in received or decisions[k] != received[k]}}
    residual = Counter()
    for k, term in truth["claim_terms"].items():
        decision = decisions.get(k)
        if decision == "APPROVED":
            residual[term["office"], k] += term["approved"]
        elif decision == "ADJUSTED_V2":
            residual[term["office"], k] += term["adjusted"]
    transfers = {}
    for ref, rev, bank, k, status, amount in z["transfers"]:
        if status != "pending" and (ref not in transfers or rev > transfers[ref][0]):
            transfers[ref] = rev, bank, k, status, amount
    for _, bank, k, status, amount in transfers.values():
        if status == "posted":
            residual[bank, k] -= amount
    callbacks = {}
    for bank, k, seq, status in z["callbacks"]:
        if (bank, k) not in callbacks or seq > callbacks[bank, k][0]:
            callbacks[bank, k] = seq, status
    out["exceptions"] = {}
    for bank in ("east", "west"):
        amounts = {k: v for (b, k), v in residual.items() if b == bank and v}
        out["settle/" + bank] = amounts
        out["exceptions"][bank] = sorted(
            k for k in amounts if callbacks.get((bank, k), (0, None))[1] != "accepted")
    return out
