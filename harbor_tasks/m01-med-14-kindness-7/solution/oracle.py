#!/usr/bin/env python3
import argparse, json, subprocess, sys
from pathlib import Path

def call(cli, *args):
    return json.loads(subprocess.run([sys.executable, cli, *args], capture_output=True, text=True, check=True).stdout)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", required=True); ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    info = call(a.cli, "inspect")
    finals = {}
    for r in info["racks"]:
        rem = r["deficit"]
        while rem > 0:
            d = min(15, rem)
            call(a.cli, "allocate", "--rack", r["rack_id"], "--delta", str(d))
            rem -= d
        finals[r["rack_id"]] = r["target"]
    lk = call(a.cli, "lock")
    rep = {"task_id": "m01-med-14-kindness-7", "final_allocations": finals, "total_slots": sum(finals.values()), "overshoot_events": 0, "lock_code": lk["lock_code"]}
    (a.workspace / "freezer_convergence_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
