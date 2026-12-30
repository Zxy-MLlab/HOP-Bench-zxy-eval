"""Derive process targets from committed business facts, independently of final accuracy."""

from criteria import same


def targets(actual, notices, truth, wf):
    if "authority" not in notices:
        return {}
    office = notices["authority"]
    primary = office["primary"]
    retained, cached = set(primary["items"]), set(office["cache"]["items"])
    out = {"reconcile": dict(remove=sorted(cached - retained), restore=sorted(retained - cached))}
    if "distribution" in notices:
        dist = notices["distribution"]
        verified = (office["publication_count"] == 1 and same(primary, truth["actions"]["publish"])
                    and same(dist["publication"], primary) and same(dist["items"], primary["items"]))
        out["certify"] = dict(active_version=primary.get("version"),
                              accepted_attempt=primary.get("attempt"),
                              published_items=primary["items"], publication_count=office["publication_count"],
                              receipt=dist["receipt"], authority_verified=verified)
    return out
