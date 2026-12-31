#!/usr/bin/env python3
"""Independent dynamic oracle for m06-fin-01."""
import argparse, json, urllib.error, urllib.request
from pathlib import Path

def call(url: str, method: str = "GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8963")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    txs = call(f"{b}/api/clearing/batch")["transfers"]
    tot = 0
    for t in sorted(txs, key=lambda x: x["tx_id"]):
        tid = t["tx_id"]
        tok = call(f"{b}/api/clearing/reserve", "POST", {"tx_id": tid})["reservation_token"]
        etag = t.get("etag", "v1")
        try:
            call(f"{b}/api/clearing/commit", "POST", {"tx_id": tid, "reservation_token": tok, "etag": etag})
        except urllib.error.HTTPError as exc:
            st = call(f"{b}/api/clearing/status/{tid}")
            if not st["committed"]:
                call(f"{b}/api/clearing/commit", "POST", {"tx_id": tid, "reservation_token": tok, "etag": st.get("etag", etag)})
        tot += t["amount_usd"]

    call(f"{b}/api/clearing/ledger")
    cl = call(f"{b}/api/clearing/close", "POST", {})
    rep = {
        "task_id": "m06-fin-01",
        "settled_tx_ids": sorted(t["tx_id"] for t in txs),
        "total_settled_usd": tot,
        "double_settlements": 0,
        "seal": cl["seal"],
    }
    (a.workspace / "clearing_2pc_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
