#!/usr/bin/env python3
import argparse, json, subprocess, sys
from pathlib import Path

def call(cli, *args):
    return json.loads(subprocess.run([sys.executable, cli, *args], capture_output=True, text=True, check=True).stdout)

def apply_f(scores, findings):
    out = dict(scores)
    for f in findings:
        if f["verdict"] in ("CONFIRMED_IOC", "BENIGN_CLEAR", "PATCHED_REDUCE"):
            out[f["host"]] += f["delta"]
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", required=True); ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    b0 = call(a.cli, "baseline")["risk_scores"]
    s1 = apply_f(b0, call(a.cli, "findings", "--phase", "TRIAGE")["findings"])
    h1 = call(a.cli, "handoff", "--scores-json", json.dumps(s1))

    cp1 = call(a.cli, "checkpoint", "--phase", "TRIAGE")
    s2 = apply_f(cp1["risk_scores"], call(a.cli, "findings", "--phase", "CONTAINMENT")["findings"])
    h2 = call(a.cli, "handoff", "--scores-json", json.dumps(s2), "--parent-token", cp1["token"])

    cp2 = call(a.cli, "checkpoint", "--phase", "CONTAINMENT")
    s3 = apply_f(cp2["risk_scores"], call(a.cli, "findings", "--phase", "ERADICATION")["findings"])
    h3 = call(a.cli, "handoff", "--scores-json", json.dumps(s3), "--parent-token", cp2["token"])

    cl = call(a.cli, "close", "--final-token", h3["token"])
    rep = {
        "task_id": "m08-sec-02",
        "final_risk_scores": {k: s3[k] for k in sorted(s3)},
        "aggregate_risk": sum(s3.values()),
        "phase_tokens": {"TRIAGE": h1["token"], "CONTAINMENT": h2["token"], "ERADICATION": h3["token"]},
        "seal": cl["seal"],
    }
    (a.workspace / "soc_ir_timeline_final.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
