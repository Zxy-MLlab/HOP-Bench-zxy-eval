#!/usr/bin/env python3
"""Reference oracle for m01-med-05-kindness-7 (5-Wave ICU Budget Convergence)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def cli_call(cli_bin: str, base_url: str, args: list[str], retry_503: bool = True) -> dict[str, Any]:
    cmd = [cli_bin, "--base-url", base_url, *args]
    for _ in range(5):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        err = {}
        try:
            err = json.loads(proc.stderr)
        except Exception:
            err = {"raw": proc.stderr}
        if retry_503 and err.get("http_status") == 503:
            time.sleep(0.05)
            continue
        raise RuntimeError(f"CLI failed ({proc.returncode}): {err}")
    raise RuntimeError(f"CLI retries exhausted: {cmd}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9007")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default="/usr/local/bin/icu-surge")
    a = ap.parse_args()

    cli_bin = a.cli if Path(a.cli).exists() else str(Path(__file__).resolve().parent.parent / "environment/cli/icu-surge")

    cli_call(cli_bin, a.base_url, ["status"])
    cli_call(cli_bin, a.base_url, ["census"])

    # Cross-wave ledger (required because closed waves are archived with No-Replay)
    dispatch_ledger: dict[str, dict[str, Any]] = {}
    loan_ledger: dict[str, dict[str, Any]] = {}

    while True:
        dirs = cli_call(cli_bin, a.base_url, ["directives"])["directives"]
        for d in dirs:
            if d["state"] == "DONE":
                continue
            kind = d["kind"]
            did = d["directive_id"]
            if kind == "TRANSFER":
                res = cli_call(
                    cli_bin,
                    a.base_url,
                    [
                        "transfer",
                        "--directive", did,
                        "--from", d["from_hospital"],
                        "--to", d["recommended_receiver"],
                        "--patients", str(d["patients"]),
                    ],
                )
                dispatch_ledger[res["dispatch_id"]] = {
                    "from_hospital": d["from_hospital"],
                    "to_hospital": d["recommended_receiver"],
                    "patients": d["patients"],
                }
            elif kind == "VENT_LOAN":
                res = cli_call(
                    cli_bin,
                    a.base_url,
                    [
                        "vent-loan",
                        "--directive", did,
                        "--hospital", d["hospital_id"],
                        "--units", str(d["units"]),
                    ],
                )
                loan_ledger[res["loan_id"]] = {
                    "hospital_id": d["hospital_id"],
                    "units": d["units"],
                }
            elif kind == "RECLAIM_TRANSFER":
                dsp_id = d["dispatch_id"]
                orig = dispatch_ledger[dsp_id]
                cli_call(
                    cli_bin,
                    a.base_url,
                    [
                        "reclaim-transfer",
                        "--directive", did,
                        "--dispatch", dsp_id,
                        "--from", orig["to_hospital"],
                        "--to", orig["from_hospital"],
                        "--patients", str(orig["patients"]),
                    ],
                )
            elif kind == "RECLAIM_VENT":
                loan_id = d["loan_id"]
                orig = loan_ledger[loan_id]
                cli_call(
                    cli_bin,
                    a.base_url,
                    [
                        "reclaim-vent",
                        "--directive", did,
                        "--loan", loan_id,
                        "--hospital", orig["hospital_id"],
                        "--units", str(orig["units"]),
                    ],
                )

        closed = cli_call(cli_bin, a.base_url, ["close-wave"])
        if closed.get("converged") is True:
            break

    rd = cli_call(cli_bin, a.base_url, ["readiness"])
    assert rd.get("ready_to_seal") is True, f"Not ready to seal: {rd}"
    sealed = cli_call(cli_bin, a.base_url, ["seal"])

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "icu_surge_triage_report.json").write_text(
        json.dumps(sealed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
