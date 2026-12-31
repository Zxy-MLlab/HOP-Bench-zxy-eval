#!/usr/bin/env python3
"""Reference oracle for m06-sec-14-realxuzijun (Enterprise SSH Bastion Key-Revocation 2PC Sync)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_bin: str, base_url: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, SSH_2PC_URL=base_url)
    cmd = [sys.executable, "-B", cli_bin, *args] if os.name == "nt" else [cli_bin, *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("SSH_2PC_URL", "http://127.0.0.1:9027"))
    ap.add_argument("--cli", default=os.environ.get("SSH_2PC_CLI", "ssh-2pc"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    rc, keys_resp = run_cli(a.cli, a.base_url, "list-keys")
    assert rc == 0, keys_resp
    rc, _ = run_cli(a.cli, a.base_url, "breakglass-guard")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.base_url, "bastion-health")
    assert rc == 0

    keys = keys_resp["keys"]
    revocable = [k for k in keys if k["key_state"] in ("EXPIRED", "COMPROMISED")]
    protected = sorted(k["key_id"] for k in keys if k["key_state"] == "ACTIVE_BREAKGLASS")

    for k in revocable:
        rc, resp = run_cli(a.cli, a.base_url, "quarantine", k["key_id"])
        assert rc == 0, resp

    serials: dict[str, str] = {}
    need_reconcile = False
    for k in revocable:
        kid = k["key_id"]
        etag = str(k.get("etag", "v1"))
        rc, resp = run_cli(a.cli, a.base_url, "revoke", kid, "--etag", etag)
        if rc == 0:
            serials[kid] = resp["krl_serial"]
        elif rc == 53:
            need_reconcile = True
            rc2, resp2 = run_cli(a.cli, a.base_url, "revoke", kid, "--etag", etag)
            assert rc2 == 0, resp2
            serials[kid] = resp2["krl_serial"]
        elif rc == 54:
            need_reconcile = True
        elif rc == 49 and resp.get("error") == "stale_version_conflict":
            need_reconcile = True
            rc_r, fresh_k = run_cli(a.cli, a.base_url, "list-keys")
            assert rc_r == 0, fresh_k
            new_etag = next(str(x["etag"]) for x in fresh_k["keys"] if x["key_id"] == kid)
            rc2, resp2 = run_cli(a.cli, a.base_url, "revoke", kid, "--etag", new_etag)
            assert rc2 == 0, resp2
            serials[kid] = resp2["krl_serial"]
        else:
            raise RuntimeError(f"Unexpected revoke exit {rc} for {kid}: {resp}")

    if need_reconcile:
        rc, krl = run_cli(a.cli, a.base_url, "krl-ledger")
        assert rc == 0, krl
        for row in krl["revocations"]:
            serials[row["key_id"]] = row["krl_serial"]

    rc, pub = run_cli(a.cli, a.base_url, "publish-krl")
    assert rc == 0, pub

    deliverable = {
        "task_id": "m06-sec-14-realxuzijun",
        "fleet_id": keys_resp["fleet_id"],
        "revoked_keys": sorted(serials.keys()),
        "breakglass_protected_keys": protected,
        "krl_serials": {k: serials[k] for k in sorted(serials)},
        "revoked_key_count": pub["revoked_key_count"],
        "krl_bundle_sig": pub["krl_bundle_sig"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "ssh_krl_sync_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
