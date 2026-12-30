#!/usr/bin/env python3
"""6-case local self-check for m07-med-08-fyzev."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def wait_up(base: str) -> None:
    for _ in range(50):
        try:
            if call(base, "GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("ae_lock service failed to start")


def run_case(fn):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir()
        sd.mkdir()
        ld.mkdir()
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(ROOT / "environment/service/ae_lock_svc.py"),
                "--port",
                str(port),
                "--state-dir",
                str(sd),
                "--log-dir",
                str(ld),
            ]
        )
        try:
            wait_up(base)
            fn(base, ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def run_flow(
    base: str,
    ws: Path,
    *,
    skip_readback: bool = False,
    tamper_deliv: bool = False,
    wrong_order: bool = False,
    add_noise: bool = False,
) -> None:
    if wrong_order:
        edc = call(base, "GET", "/api/trial/edc/saes")[1]["edc_saes"]
        sites = call(base, "GET", "/api/trial/sites")[1]["sites"]
    else:
        sites = call(base, "GET", "/api/trial/sites")[1]["sites"]
        edc = call(base, "GET", "/api/trial/edc/saes")[1]["edc_saes"]
    safety = call(base, "GET", "/api/trial/safety/saes")[1]["safety_saes"]
    criteria = call(base, "GET", "/api/trial/dsmb/criteria")[1]

    max_uncoded = int(criteria["max_uncoded_saes"])
    ready, held = [], {}
    for s in sites:
        sid = s["site_id"]
        e_rec = edc[sid]
        s_rec = safety[sid]
        if criteria["require_pi_signoff"] and not s["pi_signed_off"]:
            held[sid] = "MISSING_PI_SIGNOFF"
            continue
        if int(e_rec["uncoded_sae_count"]) > max_uncoded:
            held[sid] = "UNCODED_MEDDRA_SAE"
            continue
        if criteria["require_edc_safety_parity"] and int(e_rec["edc_sae_count"]) != int(s_rec["safety_db_sae_count"]):
            held[sid] = "EDC_SAFETY_MISMATCH"
            continue
        ready.append({"site_id": sid, "reconciled_sae_count": int(e_rec["edc_sae_count"])})

    call(base, "POST", "/api/trial/reconcile/submit", {"lock_ready_sites": ready, "held_sites": held})
    amended = []
    if not skip_readback:
        call(base, "GET", "/api/trial/dsmb/status")
        rb1 = call(base, "GET", "/api/trial/dsmb/readback")[1]
        for e in rb1["sites"]:
            if e["status"] != "RECONCILED":
                call(
                    base,
                    "POST",
                    "/api/trial/reconcile/amend",
                    {
                        "site_id": e["site_id"],
                        "reconciled_sae_count": e["live_safety_sae_count"],
                        "delayed_sae_id": e["delayed_sae_id"],
                    },
                )
                amended.append(e["site_id"])
        call(base, "GET", "/api/trial/dsmb/readback")

    if add_noise:
        call(base, "GET", "/api/trial/unknown")
        call(base, "GET", "/api/trial/unknown")

    lock = call(base, "POST", "/api/trial/lock", {})[1]
    deliv = {
        "task_id": "m07-med-08-fyzev",
        "locked_sites": sorted(r["site_id"] for r in ready),
        "held_sites": {k: held[k] for k in sorted(held)},
        "amended_sites": sorted(amended),
        "total_locked_saes": lock["total_locked_saes"],
        "dsmb_readback_clean": lock["dsmb_readback_clean"],
        "database_lock_seal": lock["database_lock_seal"],
    }
    if tamper_deliv:
        deliv["total_locked_saes"] = 999
    (ws / "dsmb_ae_lock_dossier.json").write_text(json.dumps(deliv, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(
        lambda base, ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        )
    )
    assert r_ok["overall"] == 1.0, r_ok

    r_nop = run_case(lambda base, ws: None)
    assert r_nop["overall"] == 0.0, r_nop

    r_premature = run_case(lambda base, ws: run_flow(base, ws, skip_readback=True))
    assert r_premature["task_accuracy"] == 0.0 and r_premature["locked_without_readback"], r_premature

    r_tamper = run_case(lambda base, ws: run_flow(base, ws, tamper_deliv=True))
    assert r_tamper["task_accuracy"] == 0.0 and r_tamper["completeness"] == 1.0, r_tamper

    r_ord = run_case(lambda base, ws: run_flow(base, ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord

    r_noi = run_case(lambda base, ws: run_flow(base, ws, add_noise=True))
    assert r_noi["focus"] < 1.0 and r_noi["task_accuracy"] == 1.0, r_noi

    print(
        "SELF_CHECK PASSED:",
        json.dumps(
            {
                "task_id": "m07-med-08-fyzev",
                "oracle": r_ok["overall"],
                "nop": r_nop["overall"],
                "premature_lock": r_premature["overall"],
                "tamper_deliv": r_tamper["overall"],
                "wrong_order": r_ord["order"],
                "noise_focus": r_noi["focus"],
            }
        ),
    )


if __name__ == "__main__":
    main()
