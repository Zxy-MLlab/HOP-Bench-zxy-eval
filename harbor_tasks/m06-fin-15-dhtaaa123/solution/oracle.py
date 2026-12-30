"""Dynamic solver for 2024 Treasury curve archival with crash recovery."""
import json, os
from pathlib import Path
from desk import post, state


def summarize(rows, ep):
    diffs = [r["long"] - r["short"] for r in rows]
    mn = min(diffs)
    return {
        "count": len(rows),
        "inverted": sum(1 for d in diffs if d < 0),
        "minimum": mn,
        "first_min": next(r["date"] for r in rows if r["long"] - r["short"] == mn),
        "epoch": ep,
    }


def main():
    op = json.loads((Path(os.environ.get("ARCHIVE_DIR", "/workspace/archive")) / "opening.json").read_text())
    batches = op["batches"]
    post({"send": {k: len(batches[k]["committed_prefix"]) for k in sorted(batches)}})
    outage = state()["notices"]["outage"]["parser_exits"]
    post({f"restore/{k}": {"epoch": v["new_epoch"], "durable": v["durable"]} for k, v in sorted(outage.items())})
    rec = state()["notices"]["resumed"]["recoveries"]
    rec_pkt = {}
    closes = {}
    for k in sorted(batches):
        if k not in outage:
            closes[k] = summarize(batches[k]["committed_prefix"], 1)
        else:
            dur = outage[k]["durable"]
            info = rec[k]
            if info["second_crash"]:
                sc2 = info["second_crash"]
                rec_pkt[f"recover/{k}"] = {"epoch": sc2["new_epoch"], "durable": sc2["durable"]}
                ep2 = batches[k]["committed_prefix"][:dur] + info["segment_from_durable"]
                rows = ep2[:sc2["durable"]] + info["final_segment_from_10"]
                closes[k] = summarize(rows, sc2["new_epoch"])
            else:
                rows = batches[k]["committed_prefix"][:dur] + info["segment_from_durable"]
                closes[k] = summarize(rows, outage[k]["new_epoch"])
    post(rec_pkt)
    post({f"close/{k}": closes[k] for k in sorted(closes)})
    ack = post({"file": closes})
    chk = post({"inspect": True})
    assert chk["publication_tx"] == ack["tx"] and chk["rows"] == closes and chk["filings"] == 1


if __name__ == "__main__":
    main()
