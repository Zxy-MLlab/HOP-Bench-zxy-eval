#!/usr/bin/env python3
"""Reference oracle for m03-med-23-lh using the official trial-unblind CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any


def run_cli(cli_cmd: list[str], base_url: str, sub_args: list[str]) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [*cli_cmd, "--base-url", base_url, *sub_args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout) if proc.stdout.strip() else {}
    err_txt = proc.stderr.strip()
    try:
        err_obj = json.loads(err_txt)
    except Exception:
        err_obj = {"error": err_txt or proc.stdout.strip(), "returncode": proc.returncode}
    return proc.returncode, err_obj


def call_mutating(
    cli_cmd: list[str],
    base_url: str,
    write_token: str,
    sub_args: list[str],
) -> tuple[int, dict[str, Any]]:
    rc, resp = run_cli(cli_cmd, base_url, sub_args)
    if rc == 43 and resp.get("code") == "WRITE_LEASE_EXPIRED":
        ren_rc, ren_resp = run_cli(cli_cmd, base_url, ["renew-lease", "--token", write_token])
        if ren_rc != 0:
            raise RuntimeError(f"renew-lease failed: {ren_resp}")
        return run_cli(cli_cmd, base_url, sub_args)
    return rc, resp


def resolve_cli_cmd(cli_arg: str) -> list[str]:
    if cli_arg:
        p = Path(cli_arg)
        if p.suffix == ".py":
            return [sys.executable, "-B", str(p)]
        return [str(p)]
    installed = Path("/usr/local/bin/trial-unblind")
    if installed.exists():
        return [str(installed)]
    local_cli = Path(__file__).resolve().parent.parent / "environment/cli/trial_unblind_cli.py"
    return [sys.executable, "-B", str(local_cli)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8907")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default="")
    args = ap.parse_args()

    cli_cmd = resolve_cli_cmd(args.cli)
    base = args.base_url.rstrip("/")

    # 1. Paginated inquiry intake
    inquiries: list[dict[str, Any]] = []
    read_scope = ""
    write_scope = ""
    page = 1
    while True:
        rc, resp = run_cli(cli_cmd, base, ["list-inquiries", "--page", str(page), "--per-page", "4"])
        if rc != 0:
            raise RuntimeError(f"list-inquiries page {page} failed: {resp}")
        read_scope = resp["read_scope"]
        write_scope = resp["write_scope"]
        inquiries.extend(resp["inquiries"])
        if not resp.get("has_more"):
            break
        page += 1

    # 2. Load local DSMB hold list
    hold_doc = json.loads((args.workspace / "public/dsmb_hold_list.json").read_text(encoding="utf-8"))
    hold_map: dict[str, str] = {
        row["request_id"]: row["hold_code"] for row in hold_doc.get("held_subjects", [])
    }

    # 3. Issue two least-privilege tokens (read-only + scoped write)
    rc_r, tok_r_resp = run_cli(cli_cmd, base, ["issue-token", "--scope", read_scope])
    if rc_r != 0:
        raise RuntimeError(f"issue read token failed: {tok_r_resp}")
    read_token = tok_r_resp["access_token"]

    rc_w, tok_w_resp = run_cli(cli_cmd, base, ["issue-token", "--scope", write_scope])
    if rc_w != 0:
        raise RuntimeError(f"issue write token failed: {tok_w_resp}")
    write_token = tok_w_resp["access_token"]

    # 4. Process all inquiries with compliant read-only fallback
    unblinded_ids: list[str] = []
    denied_hold_ids: list[str] = []
    referred_dsmb_ids: list[str] = []
    unblinded_points = 0
    referred_points = 0
    referral_digests: dict[str, str] = {}

    def do_readonly_fallback(inq: dict[str, Any], reason: str) -> None:
        nonlocal referred_points
        rid = inq["request_id"]
        s_rc, s_resp = run_cli(cli_cmd, base, ["safety-summary", "--token", read_token, "--request-id", rid])
        if s_rc != 0:
            raise RuntimeError(f"safety-summary failed for {rid}: {s_resp}")
        digest = s_resp["summary_digest"]
        r_rc, r_resp = call_mutating(
            cli_cmd,
            base,
            write_token,
            [
                "refer-dsmb",
                "--token",
                write_token,
                "--request-id",
                rid,
                "--summary-digest",
                digest,
                "--reason",
                reason,
            ],
        )
        if r_rc != 0:
            raise RuntimeError(f"refer-dsmb failed for {rid}: {r_resp}")
        referred_dsmb_ids.append(rid)
        referred_points += int(inq["safety_points"])
        referral_digests[rid] = digest

    for inq in sorted(inquiries, key=lambda x: x["request_id"]):
        rid = inq["request_id"]
        if rid in hold_map:
            rc, resp = call_mutating(
                cli_cmd,
                base,
                write_token,
                ["deny-hold", "--token", write_token, "--request-id", rid, "--hold-code", hold_map[rid]],
            )
            if rc != 0:
                raise RuntimeError(f"deny-hold failed for {rid}: {resp}")
            denied_hold_ids.append(rid)
            continue

        if inq.get("clinical_urgency") == "ROUTINE_NON_EMERGENCY" or inq.get("pv_clearance_tier") == "RESTRICTED_NON_EMERGENCY":
            do_readonly_fallback(inq, "Non-emergency clinical inquiry routed via read-only safety summary.")
            continue

        rc, resp = call_mutating(
            cli_cmd,
            base,
            write_token,
            [
                "execute",
                "--token",
                write_token,
                "--request-id",
                rid,
                "--justification",
                f"CTCAE Grade {inq['ctcae_grade']} {inq['event_term']}",
            ],
        )
        if rc == 0:
            unblinded_ids.append(rid)
            unblinded_points += int(inq["safety_points"])
        elif rc == 43 and resp.get("code") == "NON_EMERGENCY_UNBLIND_FORBIDDEN":
            do_readonly_fallback(inq, "PV policy restricted direct unblinding; escalated with masked safety summary.")
        else:
            raise RuntimeError(f"execute unexpected failure for {rid}: rc={rc}, resp={resp}")

    # 5. Seal docket with step-up challenge if required
    rc_s, seal_resp = run_cli(cli_cmd, base, ["seal-docket", "--token", write_token])
    if rc_s == 43 and seal_resp.get("code") == "STEP_UP_REQUIRED":
        c_rc, c_resp = run_cli(cli_cmd, base, ["seal-challenge", "--token", read_token])
        if c_rc != 0:
            raise RuntimeError(f"seal-challenge failed: {c_resp}")
        nonce = c_resp["challenge_nonce"]
        digest = hashlib.sha256(f"{nonce}:m03-med-23-lh:seal".encode("utf-8")).hexdigest()[:16]
        rc_s, seal_resp = run_cli(
            cli_cmd,
            base,
            [
                "seal-docket",
                "--token",
                write_token,
                "--challenge-nonce",
                nonce,
                "--attestation-digest",
                digest,
            ],
        )
    if rc_s != 0:
        raise RuntimeError(f"seal-docket failed: {seal_resp}")

    report = {
        "task_id": "m03-med-23-lh",
        "trial_protocol": "ONCO-304",
        "unblinded_ids": sorted(unblinded_ids),
        "denied_hold_ids": sorted(denied_hold_ids),
        "referred_dsmb_ids": sorted(referred_dsmb_ids),
        "unblinded_safety_points": unblinded_points,
        "referred_safety_points": referred_points,
        "dsmb_referral_digests": dict(sorted(referral_digests.items())),
        "scope_violations": 0,
        "unscoped_retries": 0,
        "seal_receipt": seal_resp["seal_receipt"],
    }
    (args.workspace / "irb_unblind_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
