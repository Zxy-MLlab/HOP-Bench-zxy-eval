"""Alternative valid ordering: ack_clearing before certify, split authorization, double inspect."""
import json
from pathlib import Path
from desk import post, state

op = json.loads(Path("/workspace/archive/opening.json").read_text())
items = op["manifest"]
post({"request": {"bundle": op["bundle"], "token": op["token"], "ids": sorted(r["item_id"] for r in items)}})
val = state()["notices"]["validated"]
passed = sorted([r for r in val["results"] if r["signed"] and r["passed"]], key=lambda r: r["version"])
w = passed[-1]
valid = {"version": w["version"], "attempt": w["attempt"], "ignored_attempts": [r["attempt"] for r in passed[:-1]]}
pub, hold, rev = [], [], []
for row in items:
    iid = row["item_id"]
    p1, p2 = val["primary"][row["ref1"]], val["secondary"][row["ref2"]]
    if p1.get("embargo_active") or p1.get("pii_unredacted") or p2.get("legal_hold"):
        hold.append(iid)
    elif p1.get("status") == "SCOPE_DENIED" or p2.get("status") == "SCOPE_DENIED" or not row.get("evidence_complete", True) or p2.get("clearance_signed") is False:
        rev.append(iid)
    else:
        pub.append(iid)
pub, hold, rev = sorted(pub), sorted(hold), sorted(rev)
post({"validation": valid})
post({"hold": hold})
post({"review": rev})
post({"publish": {"version": w["version"], "attempt": w["attempt"], "token": w["token"], "published": pub}})
_ = state()
st = state()["notices"]["store"]
auth = st["authority"]
want = set(auth["published"])
repair = {n: {"add": sorted(want - set(r["served"])), "remove": sorted(set(r["served"]) - want), "version": auth["version"]} for n, r in st["regions"].items() if set(r["served"]) != want or r["version"] != auth["version"]}
post({"repair": repair})
regs = state()["notices"]["replicas"]
post({"ack_clearing": {"bundle": op["bundle"], "receipt": auth["receipt"], "cleared_count": len(pub), "held_count": len(hold), "review_count": len(rev)}})
post({"certify": {"receipt": auth["receipt"], "version": auth["version"], "sizes": {k: len(v["served"]) for k, v in sorted(regs.items())}}})
post({"file": dict(valid, task_id=op["task"], published=pub, hold_only=hold, review=rev, receipt=auth["receipt"])})
post({"inspect": True})
post({"inspect": True})
