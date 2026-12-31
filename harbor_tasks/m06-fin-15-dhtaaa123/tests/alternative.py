"""Alternative valid ordering: reverse restore/recover/close individually, clean closes before recovers."""
import json, sys
from pathlib import Path
sys.path.insert(0, "/solution")
import oracle as o
from desk import post, state

op = json.loads(Path("/workspace/archive/opening.json").read_text())
batches = op["batches"]
post({"send": {k: len(batches[k]["committed_prefix"]) for k in reversed(sorted(batches))}})
outage = state()["notices"]["outage"]["parser_exits"]
for k in reversed(sorted(outage)):
    v = outage[k]
    post({f"restore/{k}": {"epoch": v["new_epoch"], "durable": v["durable"]}})
rec = state()["notices"]["resumed"]["recoveries"]
closes = {}
for k in sorted(batches):
    if k not in outage:
        closes[k] = o.summarize(batches[k]["committed_prefix"], 1)
        post({f"close/{k}": closes[k]})
for k, info in reversed(sorted(rec.items())):
    if info["second_crash"]:
        sc2 = info["second_crash"]
        post({f"recover/{k}": {"epoch": sc2["new_epoch"], "durable": sc2["durable"]}})
        dur = outage[k]["durable"]
        ep2 = batches[k]["committed_prefix"][:dur] + info["segment_from_durable"]
        rows = ep2[:sc2["durable"]] + info["final_segment_from_10"]
        closes[k] = o.summarize(rows, sc2["new_epoch"])
    else:
        dur = outage[k]["durable"]
        rows = batches[k]["committed_prefix"][:dur] + info["segment_from_durable"]
        closes[k] = o.summarize(rows, outage[k]["new_epoch"])
    post({f"close/{k}": closes[k]})
post({"file": closes})
post({"inspect": True})
post({"inspect": True})
