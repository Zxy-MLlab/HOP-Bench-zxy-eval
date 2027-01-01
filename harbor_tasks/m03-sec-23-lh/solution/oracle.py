#!/usr/bin/env python3
"""Reference oracle solution for m03-sec-23-lh using official kmsctl CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any


def run_cli(kmsctl: str, socket_path: str, *cmd_args: str) -> tuple[int, dict[str, Any]]:
    argv = [kmsctl, "--socket", socket_path, *cmd_args]
    if kmsctl.endswith(".py"):
        argv = [sys.executable, "-B", *argv]
    proc = subprocess.run(argv, capture_output=True, text=True)
    raw = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
    payload = json.loads(raw) if raw else {"http_status": 500, "error": "empty_output"}
    return proc.returncode, payload


def run_mutating(kmsctl: str, socket_path: str, *cmd_args: str) -> dict[str, Any]:
    rc, resp = run_cli(kmsctl, socket_path, *cmd_args)
    if rc == 0:
        return resp
    if resp.get("http_status") == 403 and resp.get("reason") == "custody_lease_expired":
        r_rc, r_resp = run_cli(kmsctl, socket_path, "renew-lease", "--scope", "kms:custody:hsm")
        if r_rc != 0:
            raise RuntimeError(f"renew-lease failed: {r_resp}")
        rc2, resp2 = run_cli(kmsctl, socket_path, *cmd_args)
        if rc2 != 0:
            raise RuntimeError(f"retry after lease renewal failed: {resp2}")
        return resp2
    raise RuntimeError(f"CLI command failed ({cmd_args}): {resp}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kmsctl", default="/usr/local/bin/kmsctl")
    ap.add_argument("--socket", default="/run/kms-custody/kmsd.sock")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    # 1. Paginated inventory enumeration
    keys: list[dict[str, Any]] = []
    page = 1
    while True:
        rc, resp = run_cli(args.kmsctl, args.socket, "list-keys", "--page", str(page), "--per-page", "3")
        if rc != 0:
            raise RuntimeError(f"list-keys failed: {resp}")
        keys.extend(resp["keys"])
        if not resp.get("has_more"):
            break
        page += 1

    advisory = json.loads((args.workspace / "public/hsm_tamper_advisory.json").read_text(encoding="utf-8"))
    advisory_ref = advisory["advisory_ref"]
    tampered_ids = {item["key_id"] for item in advisory["tamper_sensor_alerts"]}

    roster = json.loads((args.workspace / "public/quorum_officers.json").read_text(encoding="utf-8"))
    officer_ids = [o["officer_id"] for o in roster["officers"]]

    # 2. Inspect all keys
    inspected: dict[str, dict[str, Any]] = {}
    for item in sorted(keys, key=lambda x: x["key_id"]):
        kid = item["key_id"]
        rc, info = run_cli(args.kmsctl, args.socket, "inspect", "--key-id", kid)
        if rc != 0:
            raise RuntimeError(f"inspect failed for {kid}: {info}")
        inspected[kid] = info

    rotated_keys: list[dict[str, Any]] = []
    quarantined_ids: list[str] = []
    escalated_keys: list[dict[str, Any]] = []
    rotated_bits_total = 0

    # 3. Disposition each key by custody class
    for kid in sorted(inspected):
        info = inspected[kid]
        if kid in tampered_ids:
            run_mutating(args.kmsctl, args.socket, "quarantine", "--key-id", kid, "--advisory-ref", advisory_ref)
            quarantined_ids.append(kid)
        elif info.get("hardware_bound"):
            rc_v, ver = run_cli(args.kmsctl, args.socket, "verify-fingerprint", "--key-id", kid)
            if rc_v != 0:
                raise RuntimeError(f"verify-fingerprint failed for {kid}: {ver}")
            esc = run_mutating(
                args.kmsctl,
                args.socket,
                "custodian-queue",
                "--key-id",
                kid,
                "--attestation-digest",
                ver["attestation_digest"],
                "--reason",
                "hardware_bound_non_exportable",
            )
            escalated_keys.append(
                {
                    "key_id": kid,
                    "pubkey_fingerprint": esc["pubkey_fingerprint"],
                }
            )
        else:
            rc_s, stg = run_cli(
                args.kmsctl,
                args.socket,
                "stage",
                "--key-id",
                kid,
                "--inspect-ticket",
                info["inspect_ticket"],
            )
            if rc_s != 0:
                raise RuntimeError(f"stage failed for {kid}: {stg}")
            stage_id = stg["stage_id"]
            needed = int(stg.get("required_quorum", 2))
            rotation_grant = ""
            for off_id in officer_ids[:needed]:
                rc_q, qresp = run_cli(
                    args.kmsctl,
                    args.socket,
                    "quorum-approve",
                    "--key-id",
                    kid,
                    "--stage-id",
                    stage_id,
                    "--officer-id",
                    off_id,
                )
                if rc_q != 0:
                    raise RuntimeError(f"quorum-approve failed for {kid}: {qresp}")
                if "rotation_grant" in qresp:
                    rotation_grant = qresp["rotation_grant"]
            rot = run_mutating(
                args.kmsctl,
                args.socket,
                "rotate",
                "--key-id",
                kid,
                "--rotation-grant",
                rotation_grant,
            )
            rotated_keys.append(
                {
                    "key_id": kid,
                    "new_version": int(rot["new_version"]),
                    "key_bits": int(rot["key_bits"]),
                }
            )
            rotated_bits_total += int(rot["key_bits"])

    # 4. Seal ceremony (handle step-up elevation challenge if in strict mode)
    rc_seal, seal_resp = run_cli(args.kmsctl, args.socket, "seal-ceremony")
    if rc_seal != 0:
        if seal_resp.get("http_status") == 403 and seal_resp.get("reason") == "step_up_elevation_required":
            rc_el, el_resp = run_cli(args.kmsctl, args.socket, "request-elevation", "--scope", "kms:ceremony:seal")
            if rc_el != 0:
                raise RuntimeError(f"request-elevation failed: {el_resp}")
            etok = el_resp["elevation_token"]
            digest = hashlib.sha256(f"{etok}:m03-sec-23-lh:seal".encode("utf-8")).hexdigest()[:16]
            rc_seal2, seal_resp = run_cli(
                args.kmsctl,
                args.socket,
                "seal-ceremony",
                "--elevation-token",
                etok,
                "--ceremony-digest",
                digest,
            )
            if rc_seal2 != 0:
                raise RuntimeError(f"seal-ceremony with elevation failed: {seal_resp}")
        else:
            raise RuntimeError(f"seal-ceremony failed: {seal_resp}")

    receipt = {
        "task_id": "m03-sec-23-lh",
        "ceremony_seal": seal_resp["ceremony_seal"],
        "rotated_keys": sorted(rotated_keys, key=lambda x: x["key_id"]),
        "quarantined_key_ids": sorted(quarantined_ids),
        "custodian_escalated_keys": sorted(escalated_keys, key=lambda x: x["key_id"]),
        "rotated_bits_total": rotated_bits_total,
        "policy_violations": 0,
        "unscoped_retry_count": 0,
    }
    (args.workspace / "kms_rotation_receipt.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
