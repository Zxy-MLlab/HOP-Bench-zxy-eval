#!/usr/bin/env python3
"""Reference oracle for m01-sec-03-renpeng (Zero-Trust Micro-Segmentation & Multi-Zone KMS Rotation)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def call_cli(cli: str, sock: str | None, args: list[str], allow_fail: bool = False) -> tuple[int, dict]:
    env = os.environ.copy()
    if sock:
        env["ZT_KMS_SOCK"] = sock
    cmd = [sys.executable, "-B", cli] + args if cli.endswith(".py") else [cli] + args
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    body = json.loads(proc.stdout) if proc.stdout.strip() else {}
    if proc.returncode != 0 and not allow_fail:
        raise RuntimeError(f"zt-kms {args} failed ({proc.returncode}): {body or proc.stderr}")
    return proc.returncode, body


def drain_attestations(
    cli: str, sock: str | None, state_ref: dict
) -> None:
    while True:
        _, listed = call_cli(cli, sock, ["attest-list"])
        if int(listed.get("open_count", 0)) == 0:
            return
        for tk in listed.get("tickets", []):
            if tk["status"] in ("APPROVED", "QUARANTINED"):
                continue
            tid = tk["ticket_id"]
            fails = 0
            while True:
                rc, ev = call_cli(cli, sock, ["attest-poll", "--ticket", tid], allow_fail=True)
                if rc != 0 and ev.get("error") == "hsm_transient_503":
                    fails += 1
                    if fails == int(ev.get("sla_max_retries", 3)):
                        _, res = call_cli(
                            cli,
                            sock,
                            [
                                "attest-resolve",
                                "--ticket", tid,
                                "--action", "QUARANTINE",
                                "--epoch", str(state_ref["epoch"]),
                                "--etag", state_ref["etag"],
                            ],
                        )
                        state_ref["epoch"] = int(res["policy_epoch"])
                        state_ref["etag"] = str(res["policy_etag"])
                        break
                    continue
                if rc != 0:
                    raise RuntimeError(f"Unexpected attest-poll failure: {ev}")
                if ev.get("status") == "STALLED":
                    _, res = call_cli(
                        cli,
                        sock,
                        [
                            "attest-resolve",
                            "--ticket", tid,
                            "--action", "REROUTE",
                            "--epoch", str(state_ref["epoch"]),
                            "--etag", state_ref["etag"],
                        ],
                    )
                    state_ref["epoch"] = int(res["policy_epoch"])
                    state_ref["etag"] = str(res["policy_etag"])
                    continue
                if ev.get("final") is True and ev.get("status") == "VERIFIED":
                    _, res = call_cli(
                        cli,
                        sock,
                        [
                            "attest-resolve",
                            "--ticket", tid,
                            "--action", "APPROVE",
                            "--epoch", str(state_ref["epoch"]),
                            "--etag", state_ref["etag"],
                        ],
                    )
                    state_ref["epoch"] = int(res["policy_epoch"])
                    state_ref["etag"] = str(res["policy_etag"])
                    break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/zt-kms")
    ap.add_argument("--socket", default=None)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ns = ap.parse_args()

    _, st = call_cli(ns.cli, ns.socket, ["state"])
    call_cli(ns.cli, ns.socket, ["zones"])

    state_ref = {"epoch": int(st["policy_epoch"]), "etag": str(st["policy_etag"])}
    cert_ledger: dict[tuple[str, int], tuple[str, str]] = {}

    while True:
        _, brief = call_cli(ns.cli, ns.socket, ["stage-brief"])
        state_ref["epoch"] = int(brief["policy_epoch"])
        state_ref["etag"] = str(brief["policy_etag"])

        # 1. Execute any required cross-stage revocations from our local cross-stage ledger
        for rev in brief.get("required_cert_revocations", []):
            zid = rev["zone_id"]
            kgen = int(rev["target_key_gen"])
            reason = rev["reason"]
            serial, fp = cert_ledger[(zid, kgen)]
            _, res = call_cli(
                ns.cli,
                ns.socket,
                [
                    "cert-revoke",
                    "--zone", zid,
                    "--serial", serial,
                    "--fingerprint", fp,
                    "--reason", reason,
                    "--epoch", str(state_ref["epoch"]),
                    "--etag", state_ref["etag"],
                ],
            )
            state_ref["epoch"] = int(res["policy_epoch"])
            state_ref["etag"] = str(res["policy_etag"])

        # 2. Execute required KMS rotations and record newly minted certificates before archiving
        for rot in brief.get("required_kms_rotations", []):
            zid = rot["zone_id"]
            kgen = int(rot["target_key_gen"])
            _, res = call_cli(
                ns.cli,
                ns.socket,
                [
                    "kms-rotate",
                    "--zone", zid,
                    "--key-gen", str(kgen),
                    "--epoch", str(state_ref["epoch"]),
                    "--etag", state_ref["etag"],
                ],
            )
            cert_ledger[(zid, kgen)] = (str(res["cert_serial"]), str(res["key_fingerprint"]))
            state_ref["epoch"] = int(res["policy_epoch"])
            state_ref["etag"] = str(res["policy_etag"])

        # 3. Apply micro-segmentation target states
        for seg in brief.get("required_seg_targets", []):
            _, res = call_cli(
                ns.cli,
                ns.socket,
                [
                    "seg-apply",
                    "--zone", seg["zone_id"],
                    "--target", seg["target_seg_state"],
                    "--epoch", str(state_ref["epoch"]),
                    "--etag", state_ref["etag"],
                ],
            )
            state_ref["epoch"] = int(res["policy_epoch"])
            state_ref["etag"] = str(res["policy_etag"])

        # 4. Drain all open & dynamically spawned attestation tickets
        drain_attestations(ns.cli, ns.socket, state_ref)

        # 5. Advance stage (retrying transient_busy 503 if encountered)
        while True:
            rc, adv = call_cli(
                ns.cli,
                ns.socket,
                [
                    "stage-advance",
                    "--epoch", str(state_ref["epoch"]),
                    "--etag", state_ref["etag"],
                ],
                allow_fail=True,
            )
            if rc != 0 and adv.get("error") == "transient_busy" and adv.get("retryable"):
                continue
            if rc != 0:
                raise RuntimeError(f"stage-advance failed: {adv}")
            state_ref["epoch"] = int(adv["policy_epoch"])
            state_ref["etag"] = str(adv["policy_etag"])
            break

        if adv.get("final_converged") is True:
            break

    _, ledger = call_cli(
        ns.cli,
        ns.socket,
        [
            "seal",
            "--epoch", str(state_ref["epoch"]),
            "--etag", state_ref["etag"],
        ],
    )
    ns.workspace.mkdir(parents=True, exist_ok=True)
    (ns.workspace / "zt_kms_rotation_ledger.json").write_text(
        json.dumps(ledger, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
