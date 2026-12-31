#!/usr/bin/env python3
"""Reference oracle for m06-med-06-kindness-7 using thin CLI kit-2pc."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, env: dict, *args: str) -> tuple[int, dict]:
    cmd = [sys.executable, "-B", cli_path, *args] if cli_path.endswith("kit-2pc") else [cli_path, *args]
    p = subprocess.run(cmd, env=env, capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, json.loads(raw) if raw else {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9023")
    ap.add_argument("--cli-path", default="/usr/local/bin/kit-2pc")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    env = dict(os.environ)
    env["KIT_2PC_URL"] = a.base_url

    rc, inv = run_cli(a.cli_path, env, "list-kits")
    assert rc == 0
    rc, _ = run_cli(a.cli_path, env, "autoclave-status")
    assert rc == 0

    kits = inv["kits"]
    sterile = [k for k in kits if k["sterility_state"] == "STERILE_PASS"]
    expired = sorted(k["kit_id"] for k in kits if k["sterility_state"] != "STERILE_PASS")

    for k in sterile:
        rc, _ = run_cli(a.cli_path, env, "reserve-tray", k["kit_id"])
        assert rc == 0

    tags: dict[str, str] = {}
    need_reconcile = False
    for k in sterile:
        kid = k["kit_id"]
        etag = str(k.get("etag", "v1"))
        rc, resp = run_cli(a.cli_path, env, "release-kit", kid, "--etag", etag)
        if rc == 0:
            tags[kid] = resp["udi_release_tag"]
        elif rc == 53:
            need_reconcile = True
            rc2, resp2 = run_cli(a.cli_path, env, "release-kit", kid, "--etag", etag)
            assert rc2 == 0, resp2
            tags[kid] = resp2["udi_release_tag"]
        elif rc == 49 and resp.get("error") == "stale_version_conflict":
            need_reconcile = True
            rc_r, fresh_inv = run_cli(a.cli_path, env, "list-kits")
            assert rc_r == 0, fresh_inv
            new_etag = next(str(x["etag"]) for x in fresh_inv["kits"] if x["kit_id"] == kid)
            rc2, resp2 = run_cli(a.cli_path, env, "release-kit", kid, "--etag", new_etag)
            assert rc2 == 0, resp2
            tags[kid] = resp2["udi_release_tag"]
        elif rc == 54:
            need_reconcile = True
        else:
            raise RuntimeError(f"Unexpected release rc={rc} for {kid}: {resp}")

    if need_reconcile:
        rc, ledger = run_cli(a.cli_path, env, "release-ledger")
        assert rc == 0, ledger
        for row in ledger["released"]:
            tags[row["kit_id"]] = row["udi_release_tag"]

    rc, sealed = run_cli(a.cli_path, env, "seal-manifest")
    assert rc == 0

    out = {
        "task_id": "m06-med-06-kindness-7",
        "release_window": inv["release_window"],
        "released_kits": sorted(tags.keys()),
        "expired_blocked_kits": expired,
        "udi_release_tags": {k: tags[k] for k in sorted(tags)},
        "total_released_units": sealed["total_released_units"],
        "cssd_seal": sealed["cssd_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "sterile_kit_release.json").write_text(
        json.dumps(out, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
