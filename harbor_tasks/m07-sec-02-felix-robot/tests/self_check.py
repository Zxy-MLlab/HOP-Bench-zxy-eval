#!/usr/bin/env python3
"""6-case local self-check for m07-sec-02-felix-robot."""
from __future__ import annotations

# Ensure environment/bin and environment/cli scripts are executable on Linux
def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / 'environment'
    for _sub in ('bin', 'cli'):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try: os.chmod(_f, 0o755)
                    except OSError: pass
_hop_chmod_bins()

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
CLI_PATH = str(ROOT / "environment/cli/sbom-gate")
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call_http(base: str, method: str, path: str, body=None):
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


def run_cli(base: str, *cli_args: str, stdin_obj=None) -> dict:
    cmd = [sys.executable, "-B", CLI_PATH, "--base-url", base, *cli_args]
    inp = json.dumps(stdin_obj) if stdin_obj is not None else None
    proc = subprocess.run(cmd, input=inp, text=True, capture_output=True, check=True)
    return json.loads(proc.stdout)


def wait_up(base: str) -> None:
    for _ in range(50):
        try:
            if call_http(base, "GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("sbom_gate daemon failed to start")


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
                str(ROOT / "environment/service/sbom_gate_daemon.py"),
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
    images = run_cli(base, "images")["images"]
    sboms = {s["image_id"]: s for s in run_cli(base, "sboms")["sboms"]}
    policy = run_cli(base, "policy")
    waived_ids = {w["image_id"] for w in run_cli(base, "waivers")["active_waivers"]}

    allowed_fmts = set(policy["allowed_sbom_formats"])
    max_cves = int(policy["max_critical_cves"])
    block_copyleft = bool(policy["block_copyleft"])
    req_maint = bool(policy["require_maintainer_sig"])

    eligible = []
    rejected = {}
    for img in sorted(images, key=lambda x: x["image_id"]):
        iid = img["image_id"]
        sb = sboms[iid]
        if img["sbom_format"] not in allowed_fmts:
            rejected[iid] = "UNSUPPORTED_SBOM_FORMAT"
        elif block_copyleft and sb["copyleft_violation"]:
            rejected[iid] = "COPYLEFT_LICENSE_BLOCKED"
        elif req_maint and not img["maintainer_signed"]:
            rejected[iid] = "MISSING_MAINTAINER_SIG"
        elif int(img["critical_cves"]) > max_cves and iid not in waived_ids:
            rejected[iid] = "CRITICAL_CVE_EXCEEDED"
        else:
            eligible.append(
                {
                    "image_id": iid,
                    "oci_digest": img["oci_digest"],
                    "sbom_sha256": sb["sbom_sha256"],
                }
            )

    eval_payload = {"eligible_images": [e["image_id"] for e in eligible], "rejected_images": rejected}
    sign_payload = {"signing_key_id": policy["signing_key_id"], "images": eligible, "rejected_images": rejected}

    if wrong_order:
        run_cli(base, "sign", stdin_obj=sign_payload)
        run_cli(base, "evaluate", stdin_obj=eval_payload)
    else:
        run_cli(base, "evaluate", stdin_obj=eval_payload)
        run_cli(base, "sign", stdin_obj=sign_payload)

    resigned = []
    if not skip_readback:
        run_cli(base, "sync-status")
        rb1 = run_cli(base, "readback")
        for entry in rb1["entries"]:
            if entry["admission_status"] != "VERIFIED":
                run_cli(
                    base,
                    "resign",
                    "--image-id",
                    entry["image_id"],
                    "--oci-digest",
                    entry["oci_digest"],
                    "--sbom-sha256",
                    entry["sbom_sha256"],
                    "--reason",
                    "REKOR_ENTRY_MISSING",
                )
                resigned.append(entry["image_id"])
        run_cli(base, "readback")

    if add_noise:
        call_http(base, "GET", "/v1/nonexistent")
        call_http(base, "GET", "/v1/nonexistent")

    seal = run_cli(base, "seal")
    deliv = {
        "task_id": "m07-sec-02-felix-robot",
        "signing_key_id": policy["signing_key_id"],
        "admitted_images": sorted(e["image_id"] for e in eligible),
        "rejected_images": {k: rejected[k] for k in sorted(rejected)},
        "resigned_images": sorted(resigned),
        "verified_signatures": {k: seal["verified_signatures"][k] for k in sorted(seal["verified_signatures"])},
        "readback_verified": seal["readback_verified"],
        "release_seal": seal["release_seal"],
    }
    if tamper_deliv:
        deliv["release_seal"] = "ADMIT-SEAL-TAMPERED"
    (ws / "sbom_admission_certificate.json").write_text(json.dumps(deliv, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(
        lambda base, ws: subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "solution/oracle.py"),
                "--cli",
                CLI_PATH,
                "--base-url",
                base,
                "--workspace",
                str(ws),
            ],
            check=True,
        )
    )
    assert r_ok["overall"] == 1.0, r_ok

    r_nop = run_case(lambda base, ws: None)
    assert r_nop["overall"] == 0.0, r_nop

    r_premature = run_case(lambda base, ws: run_flow(base, ws, skip_readback=True))
    assert r_premature["task_accuracy"] == 0.0 and r_premature["sealed_without_readback"], r_premature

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
                "task_id": "m07-sec-02-felix-robot",
                "oracle": r_ok["overall"],
                "nop": r_nop["overall"],
                "premature_seal": r_premature["overall"],
                "tamper_deliv": r_tamper["overall"],
                "wrong_order": r_ord["order"],
                "noise_focus": r_noi["focus"],
            }
        ),
    )


if __name__ == "__main__":
    main()
