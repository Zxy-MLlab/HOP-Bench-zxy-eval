"""Dynamic solver for M07-SEC-14 TEL-TAP-12 roaming clearing rollout."""
import json
from pathlib import Path
from desk import post, state


def main():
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
    post({"validation": valid, "hold": hold, "review": rev})
    post({"publish": {"version": w["version"], "attempt": w["attempt"], "token": w["token"], "published": pub}})
    st = state()["notices"]["store"]
    auth = st["authority"]
    want = set(auth["published"])
    repair = {}
    for name, reg in sorted(st["regions"].items()):
        cur = set(reg["served"])
        if cur != want or reg["version"] != auth["version"]:
            repair[name] = {"add": sorted(want - cur), "remove": sorted(cur - want), "version": auth["version"]}
    post({"repair": repair})
    regs = state()["notices"]["replicas"]
    assert all(r["version"] == auth["version"] and r["served"] == sorted(want) for r in regs.values())
    post({
        "certify": {"receipt": auth["receipt"], "version": auth["version"], "sizes": {k: len(v["served"]) for k, v in sorted(regs.items())}},
        "ack_clearing": {"bundle": op["bundle"], "receipt": auth["receipt"], "cleared_count": len(pub), "held_count": len(hold), "review_count": len(rev)},
    })
    rep = dict(valid, task_id=op["task"], published=pub, hold_only=hold, review=rev, receipt=auth["receipt"])
    ack = post({"file": rep})
    chk = post({"inspect": True})
    assert chk["publication_tx"] == ack["tx"] and chk["rows"] == rep and chk["filings"] == 1


if __name__ == "__main__":
    main()
