#!/usr/bin/env python3
"""Reference oracle for m06-med-06-kindness-7 using official kit-2pc CLI."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, env: dict[str, str], *args: str) -> tuple[int, dict]:
    cmd = [sys.executable, "-B", cli_path, *args]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if proc.returncode == 0:
        raw = proc.stdout.strip()
        return 0, json.loads(raw) if raw else {}
    # On non-200, stderr has "HTTP <code>\n<json>"
    lines = [ln.strip() for ln in proc.stderr.splitlines() if ln.strip()]
    json_line = next((ln for ln in reversed(lines) if ln.startswith("{")), "")
    return proc.returncode, json.loads(json_line) if json_line else {}


def clear_expired_locks(cli_path: str, env: dict[str, str], release_window: str) -> None:
    rc, lks = run_cli(cli_path, env, "locks")
    assert rc == 0, lks
    for lk in lks.get("locks", []):
        if lk.get("lock_state") == "EXPIRED_CRASH_LOCK" and lk.get("release_window") == release_window:
            rc_u, resp_u = run_cli(cli_path, env, "release-lock", str(lk["lock_id"]))
            assert rc_u == 0, resp_u


def process_wave(
    cli_path: str,
    env: dict[str, str],
    wave_id: str,
    eligible_kits: list[str],
    release_window: str,
) -> None:
    pending = list(eligible_kits)
    checkpoint = "INIT"

    while pending:
        rc, resp = run_cli(
            cli_path,
            env,
            "dispatch-wave",
            wave_id,
            "--kits",
            ",".join(pending),
            "--checkpoint",
            checkpoint,
        )
        if rc == 0:
            checkpoint = str(resp.get("checkpoint_token", checkpoint))
            if resp.get("wave_status") == "COMPLETE":
                return
            committed = {
                r["kit_id"]
                for r in resp.get("results", [])
                if r.get("status") == "COMMITTED"
            }
            pending = [k for k in pending if k not in committed]
        elif rc == 23:
            # HTTP 423 Locked -> inspect locks and release only expired crash lock for this window
            clear_expired_locks(cli_path, env, release_window)
        elif rc == 53:
            # HTTP 503 Pre-commit transient unavailability -> retry same kits & checkpoint
            continue
        elif rc == 27:
            # HTTP 207 Multi-Status -> inspect results and checkpoint
            checkpoint = str(resp.get("checkpoint_token", checkpoint))
            results = resp.get("results", [])
            failed_pre = [r["kit_id"] for r in results if r.get("status") == "FAILED_PRE_COMMIT"]
            ambiguous = [r["kit_id"] for r in results if r.get("status") == "AMBIGUOUS_TIMEOUT"]
            if ambiguous:
                rc_c, ck = run_cli(cli_path, env, "checkpoint", wave_id)
                assert rc_c == 0, ck
                checkpoint = str(ck.get("checkpoint_token", checkpoint))
                pending = list(ck.get("pending_kits", []))
                if ck.get("wave_status") == "COMPLETE" or not pending:
                    return
            else:
                pending = failed_pre
        else:
            raise RuntimeError(f"Unexpected CLI rc={rc} for {wave_id}: {resp}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9023")
    ap.add_argument("--cli-path", default="/usr/local/bin/kit-2pc")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--proactive-unlock", action="store_true")
    args = ap.parse_args()

    env = dict(os.environ)
    env["KIT_2PC_URL"] = args.base_url

    rc, catalog = run_cli(args.cli_path, env, "catalog")
    assert rc == 0, catalog
    rc, auto = run_cli(args.cli_path, env, "autoclave")
    assert rc == 0 and auto.get("bio_indicator_pass") is True, auto

    release_window = str(catalog["release_window"])
    waves = list(catalog["waves"])
    kits = list(catalog["kits"])

    if args.proactive_unlock:
        clear_expired_locks(args.cli_path, env, release_window)

    expired = sorted(k["kit_id"] for k in kits if k["sterility_state"] != "STERILE_PASS")
    for wave_id in waves:
        eligible = [
            k["kit_id"]
            for k in kits
            if k["wave_id"] == wave_id and k["sterility_state"] == "STERILE_PASS"
        ]
        process_wave(args.cli_path, env, wave_id, eligible, release_window)

    rc, ledger = run_cli(args.cli_path, env, "ledger")
    assert rc == 0, ledger

    rc, sealed = run_cli(args.cli_path, env, "seal")
    assert rc == 0 and sealed.get("sealed") is True, sealed

    tags = {row["kit_id"]: row["udi_release_tag"] for row in ledger["released"]}
    out = {
        "task_id": "m06-med-06-kindness-7",
        "release_window": release_window,
        "released_kits": sorted(tags.keys()),
        "expired_blocked_kits": expired,
        "wave_checkpoints": ledger["wave_checkpoints"],
        "udi_release_tags": {k: tags[k] for k in sorted(tags)},
        "total_released_units": int(sealed["total_released_units"]),
        "cssd_seal": str(sealed["cssd_seal"]),
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "sterile_kit_release.json").write_text(
        json.dumps(out, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
