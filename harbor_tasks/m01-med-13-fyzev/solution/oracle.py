#!/usr/bin/env python3
import argparse, json, subprocess, sys
from pathlib import Path

def call(cli, *args):
    r = subprocess.run([sys.executable, cli, *args], capture_output=True, text=True, check=True)
    return json.loads(r.stdout)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", required=True); ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    st = call(a.cli, "status")
    charts = sorted(st["remaining"].keys())
    while not st["converged"]:
        st = call(a.cli, "advance-round")
    call(a.cli, "verify-convergence")
    sl = call(a.cli, "seal-docket")
    rep = {"task_id": "m01-med-13-fyzev", "rounds_taken": sl["rounds_taken"], "charts_closed": charts, "overshoot_count": 0, "seal": sl["seal"]}
    (a.workspace / "clinical_signoff_closure.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
