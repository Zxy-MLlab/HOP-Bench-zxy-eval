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


def safe_post(packet):
    """Post a register packet with M06 fault recovery (503 retry, 409 refresh, 504 reconcile)."""
    for _ in range(8):
        try:
            return post(packet)
        except ValueError as exc:
            err = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
            status = err.get("status")
            if status == 503:
                continue
            if status == 409 and err.get("error") == "stale_version_conflict":
                snap = state()
                packet = dict(packet, etag=snap["etag"])
                continue
            if status == 504:
                snap = state()
                recs = snap.get("records", {})
                if all(k in recs for k in packet if k not in ("etag", "_etag")):
                    return snap
                continue
            raise
    raise RuntimeError(f"failed to post packet after retries: {sorted(packet)}")


def main():
    op = json.loads((Path(os.environ.get("ARCHIVE_DIR", "/workspace/archive")) / "opening.json").read_text())
    batches = op["batches"]
    safe_post({"send": {k: len(batches[k]["committed_prefix"]) for k in sorted(batches)}})
    outage = state()["notices"]["outage"]["parser_exits"]
    safe_post({f"restore/{k}": {"epoch": v["new_epoch"], "durable": v["durable"]} for k, v in sorted(outage.items())})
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
    safe_post(rec_pkt)
    safe_post({f"close/{k}": closes[k] for k in sorted(closes)})
    # Authoritative reconciliation read before final filing
    state()
    ack = post({"file": closes})
    chk = post({"inspect": True})
    assert chk["publication_tx"] == ack["tx"] and chk["rows"] == closes and chk["filings"] == 1


if __name__ == "__main__":
    main()
