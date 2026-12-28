#!/usr/bin/env python3
import argparse, json, subprocess, sys
from pathlib import Path

def rpc(cli, method, params=None):
    req = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return json.loads(subprocess.run([sys.executable, cli, "--call", json.dumps(req)], capture_output=True, text=True, check=True).stdout)["result"]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", required=True); ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    cat = rpc(a.cli, "catalog.get")
    vals = dict(cat["items"])
    for ch in range(cat["chunks"]):
        for e in rpc(a.cli, "directives.chunk", {"chunk": ch})["entries"]:
            if e.get("tag") == "DIRECTIVE":
                if e["op"] == "adjust" and e["id"] in vals: vals[e["id"]] += e["delta"]
                elif e["op"] == "seal_hold": vals.pop(e["id"], None)
    kept = sorted(vals.keys()); net = sum(vals.values())
    res = rpc(a.cli, "audit.commit", {"kept": kept, "net": net})
    rep = {"task_id": "m04-sec-10-dhtaaa123", "kept_ids": kept, "net_value": net, "seal": res["seal"]}
    (a.workspace / "dr_replica_billing_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
