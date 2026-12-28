#!/usr/bin/env python3
"""Independent dynamic oracle for m04-fin-02."""
import argparse, json, subprocess, sys
from pathlib import Path

def call(cli: str, *args):
    r = subprocess.run([sys.executable, cli, *args], capture_output=True, text=True, check=True)
    return json.loads(r.stdout)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", required=True); ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    reg = call(a.cli, "register")
    bonds = {b["cusip"]: {"face_usd": b["face_usd"], "coupon_bps": b["coupon_bps"]} for b in reg["bonds"]}
    suspended = set()
    for q in reg["quarters"]:
        vol = call(a.cli, "volume", "--quarter", q)
        for e in vol["entries"]:
            if e.get("tag") == "BINDING_ACTION":
                c = e["cusip"]
                if e["action"] == "COUPON_STEP": bonds[c]["coupon_bps"] += e["delta_bps"]
                elif e["action"] == "PARTIAL_CALL": bonds[c]["face_usd"] += e["delta_face_usd"]
                elif e["action"] == "DEFAULT_SUSPEND": suspended.add(c)

    per_bond = {}
    for c in sorted(bonds):
        if c not in suspended:
            per_bond[c] = bonds[c]["face_usd"] * bonds[c]["coupon_bps"] // 10000
    active = sorted(per_bond.keys())
    tot = sum(per_bond.values())

    call(a.cli, "verify")
    sl = call(a.cli, "seal", "--total", str(tot), "--cusips", ",".join(active))
    rep = {
        "task_id": "m04-fin-02",
        "active_cusips": active,
        "suspended_cusips": sorted(suspended),
        "per_bond_coupon_usd": per_bond,
        "total_coupon_usd": tot,
        "seal": sl["seal"],
    }
    (a.workspace / "bond_coupon_accrual.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
