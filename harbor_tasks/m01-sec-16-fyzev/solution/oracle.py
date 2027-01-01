#!/usr/bin/env python3
"""Reference oracle for m01-sec-16-fyzev (uses official /usr/local/bin/soc-loop Unix-socket CLI)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def call_cli(cli_cmd: list[str], env: dict[str, str], *args: str) -> tuple[int, dict]:
    proc = subprocess.run([*cli_cmd, *args], capture_output=True, text=True, env=env)
    raw = (proc.stdout if proc.returncode == 0 else proc.stderr).strip()
    data = json.loads(raw) if raw else {}
    return proc.returncode, data


def must_cli(cli_cmd: list[str], env: dict[str, str], *args: str) -> dict:
    rc, data = call_cli(cli_cmd, env, *args)
    if rc != 0:
        raise RuntimeError(f"soc-loop {' '.join(args)} failed (rc={rc}): {data}")
    return data


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/soc-loop")
    ap.add_argument("--sock", default=os.environ.get("SOC_LOOP_SOCK", "/run/soc-loop/daemon.sock"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    env = os.environ.copy()
    env["SOC_LOOP_SOCK"] = a.sock
    cli_path = Path(a.cli)
    cli_cmd = [sys.executable, "-B", str(cli_path)] if cli_path.suffix == ".py" else [str(cli_path)]

    info = must_cli(cli_cmd, env, "shift-info")
    epoch = int(info["epoch"])
    etag = str(info["state_etag"])

    pods_resp = must_cli(cli_cmd, env, "pods")
    pods = {
        p["pod_id"]: {"cap": int(p["analyst_capacity"]), "alerts": int(p["active_alerts"])}
        for p in pods_resp["pods"]
    }

    archived_ledger: dict[str, dict] = {}

    while True:
        cur_wave = int(info["current_wave"]) if isinstance(info, dict) and "current_wave" in info else 1
        if cur_wave >= 3:
            revs = must_cli(cli_cmd, env, "revocations")
            epoch = int(revs["epoch"])
            etag = str(revs["state_etag"])
            for rev in revs["revocations"]:
                if rev["status"] != "PENDING":
                    continue
                fp_rec = archived_ledger[rev["fp_id"]]
                r_out = must_cli(
                    cli_cmd,
                    env,
                    "revoke-fp",
                    "--revocation",
                    rev["revocation_id"],
                    "--fp",
                    rev["fp_id"],
                    "--source-pod",
                    fp_rec["source_pod"],
                    "--rule-id",
                    fp_rec["rule_id"],
                    "--alerts",
                    str(fp_rec["dismissed_alerts"]),
                    "--epoch",
                    str(epoch),
                    "--etag",
                    etag,
                )
                epoch = int(r_out["epoch"])
                etag = str(r_out["state_etag"])
                pods[fp_rec["source_pod"]]["alerts"] += int(fp_rec["dismissed_alerts"])

        q = must_cli(cli_cmd, env, "fp-queue")
        epoch = int(q["epoch"])
        etag = str(q["state_etag"])
        bulletins = q["bulletins"]

        for b in bulletins:
            archived_ledger[b["fp_id"]] = {
                "source_pod": b["source_pod"],
                "rule_id": b["rule_id"],
                "dismissed_alerts": int(b["dismissed_alerts"]),
            }

        for b in bulletins:
            d_out = must_cli(
                cli_cmd,
                env,
                "dismiss-fp",
                "--fp",
                b["fp_id"],
                "--epoch",
                str(epoch),
                "--etag",
                etag,
            )
            epoch = int(d_out["epoch"])
            etag = str(d_out["state_etag"])
            pods[b["source_pod"]]["alerts"] -= int(b["dismissed_alerts"])

        for b in bulletins:
            overloaded = [
                (v["alerts"] - v["cap"], pid)
                for pid, v in pods.items()
                if v["alerts"] > v["cap"]
            ]
            overloaded.sort(key=lambda x: (-x[0], x[1]))
            dst = overloaded[0][1]
            r_out = must_cli(
                cli_cmd,
                env,
                "reassign-capacity",
                "--fp",
                b["fp_id"],
                "--from-pod",
                b["source_pod"],
                "--to-pod",
                dst,
                "--slots",
                str(b["dismissed_alerts"]),
                "--epoch",
                str(epoch),
                "--etag",
                etag,
            )
            epoch = int(r_out["epoch"])
            etag = str(r_out["state_etag"])
            pods[b["source_pod"]]["cap"] -= int(b["dismissed_alerts"])
            pods[dst]["cap"] += int(b["dismissed_alerts"])

        adv = must_cli(cli_cmd, env, "advance", "--epoch", str(epoch), "--etag", etag)
        epoch = int(adv["epoch"])
        etag = str(adv["state_etag"])
        if adv.get("converged") is True:
            break
        info = {"current_wave": adv["advanced_to_wave"]}
        for ev in adv.get("drift_events", []):
            if ev.get("type") == "siem_alert_surge":
                pods[ev["pod_id"]]["alerts"] += int(ev["delta_alerts"])

    ver = must_cli(cli_cmd, env, "verify-queue")
    assert ver.get("ready_to_close") is True, f"not ready to close: {ver}"
    epoch = int(ver["epoch"])
    etag = str(ver["state_etag"])

    closed = must_cli(cli_cmd, env, "close-shift", "--epoch", str(epoch), "--etag", etag)
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "soc_triage_convergence.json").write_text(
        json.dumps(closed, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
