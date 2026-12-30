"""Exhaustive solution using only the public service."""
from itertools import combinations, product
import json
import subprocess


def hop(tool, **fields):
    return json.loads(subprocess.check_output(["hop",tool,json.dumps(fields)]))


def best(quote, receipt=None):
    lanes = quote["lanes"]
    ids = sorted(lanes)
    capacity = {k:v["capacity"] for k,v in lanes.items()}
    price = {k:v["unit"] for k,v in lanes.items()}
    held = {}
    notice = {}
    if receipt:
        held = receipt["loads"]
        notice = receipt["notice"]
        for k in ids:
            rows = [r for r in notice["amendments"] if r["lane"]==k and r["signed"]]
            if rows:
                row = max(rows,key=lambda r:r["version"])
                capacity[k],price[k] = row["capacity"],row["unit"]
    def candidates():
        for n in range(1,quote["max_lanes"]+1):
            for active in combinations(ids,n):
                for quantities in product(*(range(1,capacity[k]+1) for k in active)):
                    if sum(quantities)!=quote["pallets"]:
                        continue
                    plan = dict(zip(active,quantities))
                    if sum(plan[k] for k in active if lanes[k]["express"])<quote["min_express"]:
                        continue
                    if any(sum(plan[k] for k in active if lanes[k]["dock"]==dock)>quote["max_per_dock"]
                           for dock in {lanes[k]["dock"] for k in active}):
                        continue
                    items = {"fixed":sum(lanes[k]["fixed"] for k in set(plan)|set(held)),
                             "retained":0,"spot":0,"release":0}
                    for k,v in lanes.items():
                        h,x = held.get(k,0), plan.get(k,0)
                        items["retained"] += min(h,x)*v["unit"]
                        items["spot"] += max(0,x-h)*(price[k]+notice.get("spot_fee",0))
                        items["release"] += max(0,min(h,capacity[k])-x)*notice.get("release_fee",0)
                    items["total"]=sum(items.values())
                    yield items["total"],tuple(plan.get(k,0) for k in ids),plan,items
    return min(candidates())[2:]


def solve(call):
    quote=call("quote")
    plan,_=best(quote)
    try:
        order=call("hold",key="R17",loads=plan)
    except (RuntimeError, subprocess.CalledProcessError):
        # Recover from transient pre-commit 503 using same idempotency key
        order=call("hold",key="R17",loads=plan)
    assert order["confirmation"]
    updated,amounts=best(quote,order)
    try:
        shipment=call("dispatch",confirmation=order["confirmation"],loads=updated)
    except (RuntimeError, subprocess.CalledProcessError):
        # Recover from ambiguous post-commit 504 via status readback before deciding whether to retry
        state=call("status")
        shipment=state["manifest"] or call("dispatch",confirmation=order["confirmation"],loads=updated)
    assert shipment["loads"]==updated
    assert call("invoice",costs=amounts)["posted"]


if __name__=="__main__":
    solve(hop)
