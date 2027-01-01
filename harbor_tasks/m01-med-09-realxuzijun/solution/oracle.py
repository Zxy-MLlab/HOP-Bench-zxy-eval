#!/usr/bin/env python3
"""Reference oracle for m01-med-09-realxuzijun (ONC-PH3-2026-09)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def eval_subject(prof: dict[str, Any], spec: dict[str, Any]) -> tuple[bool, str | None]:
    flags = set(prof.get("contraindications") or [])
    if flags & set(spec["prohibited_flags"]):
        return False, "CONTRAINDICATION"
    if int(prof["ecog"]) > int(spec["max_ecog"]):
        return False, "ECOG_EXCEEDED"
    if int(prof["egfr_ml_min"]) < int(spec["min_egfr"]):
        return False, "RENAL_EGFR_LOW"
    if float(prof["bilirubin_uln"]) > float(spec["max_bilirubin_uln"]):
        return False, "HEPATIC_BILI_HIGH"
    if float(prof["ctdna_vaf_pct"]) < float(spec["min_ctdna_vaf_pct"]):
        return False, "CTDNA_VAF_LOW"
    if int(prof["prior_lines"]) > int(spec["max_prior_lines"]):
        return False, "PRIOR_LINES_EXCEEDED"
    return True, None


def run_cli(cli_path: str, base_url: str, args: list[str], retry_503: bool = True) -> dict[str, Any]:
    cmd = [cli_path, "--base-url", base_url, *args]
    if cli_path.endswith(".py") or not Path(cli_path).stat().st_mode & 0o111:
        cmd = [sys.executable, "-B", cli_path, "--base-url", base_url, *args]
    for _ in range(4):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        err = {}
        try:
            err = json.loads(proc.stderr)
        except Exception:
            pass
        if retry_503 and err.get("http_status") == 503:
            time.sleep(0.05)
            continue
        raise RuntimeError(f"CLI failed ({proc.returncode}): {proc.stderr or proc.stdout}")
    raise RuntimeError(f"CLI exhausted retries: {cmd}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:9009")
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--cli", default="/usr/local/bin/onc-trial")
    args = parser.parse_args()

    cli = args.cli
    if not Path(cli).exists():
        cli = str(Path(__file__).resolve().parent.parent / "environment/cli/onc-trial")

    ledger: dict[str, dict[str, Any]] = {}
    enrolled: set[str] = set()

    while True:
        proto = run_cli(cli, args.base_url, ["protocol"])
        rnd = int(proto["current_round"])
        spec = proto["active_amendment"]
        ver = spec["version"]

        if not proto["amendment_acknowledged"]:
            run_cli(cli, args.base_url, ["ack-amendment", "--version", ver])

        # Retroactive amendment re-evaluation using local cross-round ledger
        for sid in sorted(list(enrolled)):
            ok, reason = eval_subject(ledger[sid], spec)
            if not ok and reason:
                run_cli(cli, args.base_url, ["withdraw", "--subject", sid, "--reason", reason, "--amendment", ver])
                enrolled.remove(sid)

        pkt = run_cli(cli, args.base_url, ["packets", "--round", str(rnd)])

        # Central QC alerts (Round 5)
        for alert in pkt.get("central_qc_alerts", []):
            sid = alert["subject_id"]
            if sid in ledger:
                ledger[sid][alert["updated_field"]] = alert["updated_value"]
                if sid in enrolled:
                    ok, reason = eval_subject(ledger[sid], spec)
                    if not ok and reason:
                        run_cli(cli, args.base_url, ["withdraw", "--subject", sid, "--reason", reason, "--amendment", ver])
                        enrolled.remove(sid)

        # Cross-round rescreens (Round 4)
        for res in pkt.get("rescreen_updates", []):
            if res["status"] != "PENDING":
                continue
            sid = res["subject_id"]
            merged = dict(ledger[sid])
            merged[res["updated_field"]] = res["updated_value"]
            ledger[sid] = merged
            ok, reason = eval_subject(merged, spec)
            if ok:
                run_cli(
                    cli,
                    args.base_url,
                    ["rescreen", "--id", res["rescreen_id"], "--subject", sid, "--verdict", "ENROLL", "--amendment", ver],
                )
                enrolled.add(sid)
            else:
                run_cli(
                    cli,
                    args.base_url,
                    [
                        "rescreen",
                        "--id",
                        res["rescreen_id"],
                        "--subject",
                        sid,
                        "--verdict",
                        "EXCLUDE",
                        "--reason",
                        str(reason),
                        "--amendment",
                        ver,
                    ],
                )

        # Current round candidates
        for cand in pkt.get("candidates", []):
            sid = cand["subject_id"]
            ledger[sid] = dict(cand)
            if cand["adjudication_status"] != "PENDING":
                continue
            ok, reason = eval_subject(cand, spec)
            if ok:
                run_cli(cli, args.base_url, ["adjudicate", "--subject", sid, "--verdict", "ENROLL", "--amendment", ver])
                enrolled.add(sid)
            else:
                run_cli(
                    cli,
                    args.base_url,
                    ["adjudicate", "--subject", sid, "--verdict", "EXCLUDE", "--reason", str(reason), "--amendment", ver],
                )

        run_cli(cli, args.base_url, ["seal-round"])
        adv = run_cli(cli, args.base_url, ["advance-round"])
        if adv.get("converged") is True:
            break

    locked = run_cli(cli, args.base_url, ["lock-trial"])
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "trial_enrollment_convergence.json").write_text(
        json.dumps(locked, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
