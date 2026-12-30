#!/usr/bin/env python3
"""6-case local self-check for m07-sec-01-felix-robot."""
from __future__ import annotations

import hashlib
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
    raise RuntimeError("soc2_att service failed to start")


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
                str(ROOT / "environment/service/soc2_att_svc.py"),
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
    controls = call(base, "GET", "/api/soc2/controls")[1]["controls"]
    artifacts = {a["control_id"]: a for a in call(base, "GET", "/api/soc2/artifacts/manifest")[1]["artifacts"]}
    policy = call(base, "GET", "/api/soc2/policy")[1]
    waivers = {w["control_id"]: w["reason_code"] for w in call(base, "GET", "/api/soc2/exemptions")[1]["waivers"]}

    in_scope = set(policy["in_scope_tiers"])
    min_ret = int(policy["min_retention_days"])
    reject_pii = bool(policy["reject_unredacted_pii"])

    eligible = []
    excluded = {}
    for c in sorted(controls, key=lambda x: x["control_id"]):
        cid = c["control_id"]
        art = artifacts[cid]
        if cid in waivers:
            excluded[cid] = waivers[cid]
        elif c["scope_tier"] not in in_scope or int(c["retention_days"]) < min_ret:
            excluded[cid] = "OUT_OF_AUDIT_SCOPE"
        elif reject_pii and art["contains_pii_unredacted"]:
            excluded[cid] = "UNREDACTED_PII_BLOCKED"
        elif int(art["file_bytes"]) < int(c["required_min_bytes"]):
            excluded[cid] = "TRUNCATED_ARTIFACT"
        else:
            eligible.append((cid, art["computed_sha256"]))

    prev = policy["hash_chain_genesis"]
    chain_links = []
    for cid, sha in eligible:
        link_hash = hashlib.sha256(f"{prev}:{cid}:{sha}".encode("utf-8")).hexdigest()
        chain_links.append({"control_id": cid, "computed_sha256": sha, "link_hash": link_hash})
        prev = link_hash
    chain_root = prev

    if wrong_order:
        call(base, "POST", "/api/soc2/stage", {"artifacts": chain_links, "excluded_controls": excluded})
        call(base, "POST", "/api/soc2/chain/preview", {"chain_links": chain_links, "chain_root": chain_root, "excluded_controls": excluded})
    else:
        call(base, "POST", "/api/soc2/chain/preview", {"chain_links": chain_links, "chain_root": chain_root, "excluded_controls": excluded})
        call(base, "POST", "/api/soc2/stage", {"artifacts": chain_links, "excluded_controls": excluded})

    reuploaded = []
    if not skip_readback:
        call(base, "GET", "/api/soc2/vault/status")
        rb1 = call(base, "GET", "/api/soc2/vault/readback")[1]
        for entry in rb1["entries"]:
            if entry["status"] != "MATCHED":
                call(
                    base,
                    "POST",
                    "/api/soc2/stage/reupload",
                    {
                        "control_id": entry["control_id"],
                        "computed_sha256": entry["expected_sha256"],
                        "reupload_reason": "VAULT_DIGEST_CORRUPTION",
                    },
                )
                reuploaded.append(entry["control_id"])
        call(base, "GET", "/api/soc2/vault/readback")

    if add_noise:
        call(base, "GET", "/api/soc2/unknown")
        call(base, "GET", "/api/soc2/unknown")

    seal = call(base, "POST", "/api/soc2/attest/seal", {})[1]
    deliv = {
        "task_id": "m07-sec-01-felix-robot",
        "staged_controls": sorted(x["control_id"] for x in chain_links),
        "excluded_controls": {k: excluded[k] for k in sorted(excluded)},
        "reuploaded_controls": sorted(reuploaded),
        "verified_chain_root": seal["verified_chain_root"],
        "readback_verified": seal["readback_verified"],
        "attestation_seal": seal["attestation_seal"],
    }
    if tamper_deliv:
        deliv["verified_chain_root"] = "0" * 64
    (ws / "soc2_attestation_package.json").write_text(json.dumps(deliv, indent=2) + "\n", encoding="utf-8")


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
                "task_id": "m07-sec-01-felix-robot",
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
