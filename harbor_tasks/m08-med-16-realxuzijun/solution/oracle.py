#!/usr/bin/env python3
"""Reference oracle for m08-med-16-realxuzijun (Trauma Center Massive Transfusion 3-Phase Handoff)."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: Path, base_url: str, *args: str) -> dict:
    cmd = [sys.executable, "-B", str(cli_path), "--url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def apply_phase_orders(prior_bays: dict, orders: dict) -> dict:
    out = {}
    for bid in sorted(prior_bays.keys()):
        prev = prior_bays[bid]
        ord_d = orders[bid]
        prbc = int(prev["prbc_units"]) + int(ord_d["add_prbc"])
        ffp = int(prev["ffp_units"]) + int(ord_d["add_ffp"])
        plt = int(prev["plt_packs"]) + int(ord_d["add_plt"])
        cryst = int(prev["crystalloid_ml"]) + int(ord_d["add_crystalloid_ml"])
        txa_bonus = 0.3 if bool(ord_d["txa_given"]) else 0.0
        lactate = round(max(0.5, float(prev["lactate_mmol"]) + float(ord_d["lactate_delta"]) - txa_bonus), 1)
        gap = prbc - ffp
        if lactate >= 4.5 or gap >= 3 or (prbc >= 6 and plt < 2):
            alert = "CRITICAL_COAG"
        elif gap >= 2 or lactate >= 3.0 or cryst >= 3000:
            alert = "RATIO_DRIFT"
        else:
            alert = "BALANCED"
        out[bid] = {
            "prbc_units": prbc,
            "ffp_units": ffp,
            "plt_packs": plt,
            "crystalloid_ml": cryst,
            "lactate_mmol": lactate,
            "mtp_alert": alert,
        }
    return out


def build_report(genesis_digest: str, phase_digests: dict, final_bays: dict) -> dict:
    alerts = [v["mtp_alert"] for v in final_bays.values()]
    return {
        "task_id": "m08-med-16-realxuzijun",
        "genesis_digest": genesis_digest,
        "phase_digests": phase_digests,
        "final_bays": final_bays,
        "summary": {
            "total_bays": len(final_bays),
            "balanced_count": alerts.count("BALANCED"),
            "ratio_drift_count": alerts.count("RATIO_DRIFT"),
            "critical_coag_count": alerts.count("CRITICAL_COAG"),
            "total_prbc_units": sum(v["prbc_units"] for v in final_bays.values()),
            "total_ffp_units": sum(v["ffp_units"] for v in final_bays.values()),
            "total_plt_packs": sum(v["plt_packs"] for v in final_bays.values()),
            "max_lactate_mmol": round(max(v["lactate_mmol"] for v in final_bays.values()), 1),
        },
    }


def run_oracle(cli_path: Path, base_url: str, workspace: Path) -> dict:
    opening = run_cli(cli_path, base_url, "opening")
    genesis = opening["genesis_digest"]

    # ED_ARRIVAL
    ord1 = run_cli(cli_path, base_url, "orders", "ED_ARRIVAL")["orders"]
    st1 = apply_phase_orders(opening["bays"], ord1)
    r1 = run_cli(
        cli_path,
        base_url,
        "handoff",
        "--phase",
        "ED_ARRIVAL",
        "--parent-digest",
        genesis,
        "--payload",
        json.dumps(st1),
    )

    # OR_HEMOSTASIS (reload ED_ARRIVAL checkpoint BEFORE pulling OR orders)
    cp1 = run_cli(cli_path, base_url, "checkpoint", "ED_ARRIVAL")
    ord2 = run_cli(cli_path, base_url, "orders", "OR_HEMOSTASIS")["orders"]
    st2 = apply_phase_orders(cp1["bays"], ord2)
    r2 = run_cli(
        cli_path,
        base_url,
        "handoff",
        "--phase",
        "OR_HEMOSTASIS",
        "--parent-digest",
        cp1["handoff_digest"],
        "--payload",
        json.dumps(st2),
    )

    # ICU_STABILIZE (reload OR_HEMOSTASIS checkpoint)
    cp2 = run_cli(cli_path, base_url, "checkpoint", "OR_HEMOSTASIS")
    ord3 = run_cli(cli_path, base_url, "orders", "ICU_STABILIZE")["orders"]
    st3 = apply_phase_orders(cp2["bays"], ord3)
    r3 = run_cli(
        cli_path,
        base_url,
        "handoff",
        "--phase",
        "ICU_STABILIZE",
        "--parent-digest",
        cp2["handoff_digest"],
        "--payload",
        json.dumps(st3),
    )

    # Close protocol
    run_cli(cli_path, base_url, "close", "--final-digest", r3["handoff_digest"])

    phase_digests = {
        "ED_ARRIVAL": r1["handoff_digest"],
        "OR_HEMOSTASIS": r2["handoff_digest"],
        "ICU_STABILIZE": r3["handoff_digest"],
    }
    report = build_report(genesis, phase_digests, st3)
    out_path = workspace / "mtp_resuscitation_handoff_report.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", type=Path, default=Path("/usr/local/bin/mtp-handoff"))
    ap.add_argument("--base-url", default="http://127.0.0.1:8981")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.cli, args.base_url, args.workspace)


if __name__ == "__main__":
    main()
