#!/usr/bin/env python3
"""Reference oracle for m08-med-07-realxuzijun (NICU Ventilator Parameter 3-Shift Continuity)."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, args: list[str]) -> dict:
    if cli_path.endswith("nicu-shift") and sys.platform == "win32":
        cmd = [sys.executable, "-B", cli_path, "--url", base_url, *args]
    else:
        cmd = [cli_path, "--url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def apply_shift_orders(prev_bassinets: dict, orders: dict) -> dict:
    updated = {}
    for bid in sorted(prev_bassinets.keys()):
        st = prev_bassinets[bid]
        od = orders[bid]
        fio2_pct = max(21, min(100, int(st["fio2_pct"]) + int(od["fio2_delta"])))
        peep_cmh2o = round(max(4.0, min(10.0, float(st["peep_cmh2o"]) + float(od["peep_delta"]))), 1)
        pip_cmh2o = max(12, min(34, int(st["pip_cmh2o"]) + int(od["pip_delta"])))
        rr_bpm = max(15, min(65, int(st["rr_bpm"]) + int(od["rr_delta"])))
        driving_pressure = round(pip_cmh2o - peep_cmh2o, 1)
        pco2 = int(od["abg_pco2_mmhg"])
        if fio2_pct >= 60 or driving_pressure >= 18.0:
            alert = "HIGH_O2_ESCALATION"
        elif pco2 > 55:
            alert = "HYPERCAPNIA_WATCH"
        else:
            alert = "WEANING_STABLE"
        updated[bid] = {
            "fio2_pct": fio2_pct,
            "peep_cmh2o": peep_cmh2o,
            "pip_cmh2o": pip_cmh2o,
            "rr_bpm": rr_bpm,
            "driving_pressure": driving_pressure,
            "oxygenation_alert": alert,
        }
    return updated


def run_oracle(cli_path: str, base_url: str, workspace: Path) -> dict:
    # Shift 1: DAY
    opening = run_cli(cli_path, base_url, ["opening"])
    day_orders = run_cli(cli_path, base_url, ["orders", "DAY"])["orders"]
    day_state = apply_shift_orders(opening["bassinets"], day_orders)
    run_cli(
        cli_path,
        base_url,
        [
            "handoff",
            "--shift",
            "DAY",
            "--parent-digest",
            opening["genesis_digest"],
            "--payload",
            json.dumps(day_state),
        ],
    )

    # Shift 2: SWING (reload persisted DAY checkpoint)
    day_cp = run_cli(cli_path, base_url, ["checkpoint", "DAY"])
    swing_orders = run_cli(cli_path, base_url, ["orders", "SWING"])["orders"]
    swing_state = apply_shift_orders(day_cp["bassinets"], swing_orders)
    run_cli(
        cli_path,
        base_url,
        [
            "handoff",
            "--shift",
            "SWING",
            "--parent-digest",
            day_cp["handoff_digest"],
            "--payload",
            json.dumps(swing_state),
        ],
    )

    # Shift 3: NIGHT (reload persisted SWING checkpoint)
    swing_cp = run_cli(cli_path, base_url, ["checkpoint", "SWING"])
    night_orders = run_cli(cli_path, base_url, ["orders", "NIGHT"])["orders"]
    night_state = apply_shift_orders(swing_cp["bassinets"], night_orders)
    night_res = run_cli(
        cli_path,
        base_url,
        [
            "handoff",
            "--shift",
            "NIGHT",
            "--parent-digest",
            swing_cp["handoff_digest"],
            "--payload",
            json.dumps(night_state),
        ],
    )

    # Close 24-hour continuity log
    close_res = run_cli(
        cli_path,
        base_url,
        ["close", "--final-digest", night_res["handoff_digest"]],
    )

    high_o2 = sum(1 for v in night_state.values() if v["oxygenation_alert"] == "HIGH_O2_ESCALATION")
    hypercapnia = sum(1 for v in night_state.values() if v["oxygenation_alert"] == "HYPERCAPNIA_WATCH")
    weaning = sum(1 for v in night_state.values() if v["oxygenation_alert"] == "WEANING_STABLE")
    mean_fio2 = round(sum(v["fio2_pct"] for v in night_state.values()) / len(night_state), 2)
    max_dp = round(max(v["driving_pressure"] for v in night_state.values()), 1)

    report = {
        "task_id": "m08-med-07-realxuzijun",
        "shifts_completed": ["DAY", "SWING", "NIGHT"],
        "chain_digests": close_res["chain_digests"],
        "final_bassinets": night_state,
        "high_o2_escalation_count": high_o2,
        "hypercapnia_watch_count": hypercapnia,
        "weaning_stable_count": weaning,
        "mean_fio2_pct": mean_fio2,
        "max_driving_pressure": max_dp,
    }

    workspace.mkdir(parents=True, exist_ok=True)
    out_path = workspace / "nicu_ventilator_continuity_report.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/nicu-shift")
    ap.add_argument("--base-url", default="http://127.0.0.1:8979")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.cli, args.base_url, args.workspace)


if __name__ == "__main__":
    main()
