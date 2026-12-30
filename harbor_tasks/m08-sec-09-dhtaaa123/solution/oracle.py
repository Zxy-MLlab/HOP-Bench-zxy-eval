#!/usr/bin/env python3
"""Reference oracle for m08-sec-09-dhtaaa123 (Forensic Chain-of-Custody 3-Custodian Evidence Handoff)."""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, args: list[str], env: dict | None = None) -> dict:
    cmd = [sys.executable, "-B", cli_path, *args] if cli_path.endswith(".py") else [cli_path, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True, env=env)
    return json.loads(proc.stdout)


def apply_custodian_events(images: dict, events: list[dict], custodian: str) -> dict:
    updated = copy.deepcopy(images)
    for ev in sorted(events, key=lambda x: x["seq"]):
        img_id = ev["image_id"]
        etype = ev["event_type"]
        st = updated[img_id]
        if etype == "CATALOG_ARTIFACTS":
            st["artifact_count"] = int(st["artifact_count"]) + int(ev["artifact_delta"])
            st["integrity_score"] = max(0, min(100, int(st["integrity_score"]) + int(ev["integrity_delta"])))
        elif etype == "VERIFY_SECTOR_HASH":
            st["integrity_score"] = max(0, min(100, int(st["integrity_score"]) + int(ev["integrity_delta"])))
            if ev.get("clears_seal_break"):
                st["seal_broken"] = False
        elif etype == "SEAL_BREAK_ALERT":
            st["integrity_score"] = max(0, int(st["integrity_score"]) - int(ev["integrity_penalty"]))
            st["seal_broken"] = True
        elif etype == "CORRUPT_SECTOR_EXCLUDE":
            st["excluded"] = True
        elif etype in ("NOISE_PING", "DUPLICATE_LOG"):
            continue

    for st in updated.values():
        if st["excluded"]:
            st["custody_status"] = "EXCLUDED_CORRUPT"
            st["tamper_alert"] = True
        elif st["seal_broken"] or int(st["integrity_score"]) < int(st["min_integrity"]):
            st["custody_status"] = "QUARANTINED_TAMPER"
            st["tamper_alert"] = True
        elif custodian == "TRIAGE":
            st["custody_status"] = "SEIZED"
            st["tamper_alert"] = False
        elif custodian == "IMAGING":
            st["custody_status"] = "ACQUIRED"
            st["tamper_alert"] = False
        else:
            st["custody_status"] = "ANALYZED"
            st["tamper_alert"] = False

    return updated


def run_oracle(cli_path: str, workspace: Path, env: dict | None = None) -> dict:
    # Phase A: TRIAGE
    opening = run_cli(cli_path, ["opening"], env=env)
    triage_events = run_cli(cli_path, ["events", "--custodian", "TRIAGE"], env=env)["events"]
    triage_images = apply_custodian_events(opening["images"], triage_events, "TRIAGE")
    r_triage = run_cli(
        cli_path,
        [
            "handoff",
            "--custodian",
            "TRIAGE",
            "--parent-digest",
            opening["genesis_digest"],
            "--images-json",
            json.dumps(triage_images, sort_keys=True),
        ],
        env=env,
    )

    # Phase B: IMAGING
    cp_triage = run_cli(cli_path, ["checkpoint", "--custodian", "TRIAGE"], env=env)
    imaging_events = run_cli(cli_path, ["events", "--custodian", "IMAGING"], env=env)["events"]
    imaging_images = apply_custodian_events(cp_triage["images"], imaging_events, "IMAGING")
    r_imaging = run_cli(
        cli_path,
        [
            "handoff",
            "--custodian",
            "IMAGING",
            "--parent-digest",
            cp_triage["handoff_digest"],
            "--images-json",
            json.dumps(imaging_images, sort_keys=True),
        ],
        env=env,
    )

    # Phase C: LAB_ANALYSIS
    cp_imaging = run_cli(cli_path, ["checkpoint", "--custodian", "IMAGING"], env=env)
    lab_events = run_cli(cli_path, ["events", "--custodian", "LAB_ANALYSIS"], env=env)["events"]
    lab_images = apply_custodian_events(cp_imaging["images"], lab_events, "LAB_ANALYSIS")
    r_lab = run_cli(
        cli_path,
        [
            "handoff",
            "--custodian",
            "LAB_ANALYSIS",
            "--parent-digest",
            cp_imaging["handoff_digest"],
            "--images-json",
            json.dumps(lab_images, sort_keys=True),
        ],
        env=env,
    )

    # Phase D: Verify chain & finalize
    cp_lab = run_cli(cli_path, ["checkpoint", "--custodian", "LAB_ANALYSIS"], env=env)
    vc = run_cli(cli_path, ["verify-chain", "--final-digest", cp_lab["handoff_digest"]], env=env)
    fin = run_cli(cli_path, ["finalize", "--final-digest", cp_lab["handoff_digest"]], env=env)

    final_images = cp_lab["images"]
    dossier = {
        "task_id": opening["task_id"],
        "case_id": opening["case_id"],
        "custodian_digests": {
            "TRIAGE": r_triage["handoff_digest"],
            "IMAGING": r_imaging["handoff_digest"],
            "LAB_ANALYSIS": r_lab["handoff_digest"],
        },
        "chain_fingerprint": vc["chain_fingerprint"],
        "final_images": final_images,
        "admissible_images": sorted(iid for iid, st in final_images.items() if st["custody_status"] == "ANALYZED"),
        "quarantined_images": sorted(
            iid for iid, st in final_images.items() if st["custody_status"] == "QUARANTINED_TAMPER"
        ),
        "excluded_images": sorted(
            iid for iid, st in final_images.items() if st["custody_status"] == "EXCLUDED_CORRUPT"
        ),
        "total_artifacts_extracted": sum(int(st["artifact_count"]) for st in final_images.values()),
        "custody_seal": fin["custody_seal"],
    }
    (workspace / "forensic_custody_dossier.json").write_text(
        json.dumps(dossier, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return dossier


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/forensic-coc")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.cli, args.workspace)


if __name__ == "__main__":
    main()
