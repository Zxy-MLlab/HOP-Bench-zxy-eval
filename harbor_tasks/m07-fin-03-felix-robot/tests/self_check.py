#!/usr/bin/env python3
"""6-case local self-check for m07-fin-03-felix-robot."""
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
    raise RuntimeError("repo_signoff service failed to start")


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
                str(ROOT / "environment/service/repo_signoff_svc.py"),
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
        elig = call(base, "GET", "/api/repo/eligibility")[1]
        trades = call(base, "GET", "/api/repo/trades")[1]["trades"]
    else:
        trades = call(base, "GET", "/api/repo/trades")[1]["trades"]
        elig = call(base, "GET", "/api/repo/eligibility")[1]
    prices = call(base, "GET", "/api/repo/collateral/prices")[1]["prices_usd"]
    haircuts = call(base, "GET", "/api/repo/haircuts")[1]["haircuts"]

    elig_classes = set(elig["eligible_asset_classes"])
    restricted = set(elig["restricted_counterparties"])
    allocs, excl = [], {}
    for t in trades:
        tid = t["trade_id"]
        if t["counterparty"] in restricted:
            excl[tid] = "RESTRICTED_COUNTERPARTY"
            continue
        if t["collateral_asset_class"] not in elig_classes:
            excl[tid] = "INELIGIBLE_ASSET_CLASS"
            continue
        interest = round(t["cash_principal_usd"] * (t["repo_rate_bps"] / 10000.0) * (t["term_days"] / 360.0), 2)
        req_cov = round(t["cash_principal_usd"] + interest, 2)
        adj_val = round(t["collateral_qty"] * prices[t["collateral_cusip"]] * (1.0 - haircuts[t["collateral_asset_class"]]), 2)
        if adj_val < req_cov:
            excl[tid] = "COLLATERAL_DEFICIT"
            continue
        allocs.append({"trade_id": tid, "haircut_adjusted_value_usd": adj_val})

    call(base, "POST", "/api/repo/allocate", {"allocations": allocs, "excluded_trades": excl})
    amended = []
    if not skip_readback:
        call(base, "GET", "/api/repo/clearing/status")
        rb1 = call(base, "GET", "/api/repo/clearing/readback")[1]
        for e in rb1["entries"]:
            if e["status"] != "MATCHED":
                call(
                    base,
                    "POST",
                    "/api/repo/allocate/amend",
                    {
                        "trade_id": e["trade_id"],
                        "haircut_adjusted_value_usd": e["expected_adjusted_value_usd"],
                        "reason": "STALE_HAIRCUT_ECHO",
                    },
                )
                amended.append(e["trade_id"])
        call(base, "GET", "/api/repo/clearing/readback")

    if add_noise:
        call(base, "GET", "/api/repo/nonexistent")
        call(base, "GET", "/api/repo/nonexistent")

    seal = call(base, "POST", "/api/repo/seal", {})[1]
    deliv = {
        "task_id": "m07-fin-03-felix-robot",
        "eligible_trades": sorted(a["trade_id"] for a in allocs),
        "excluded_trades": {k: excl[k] for k in sorted(excl)},
        "amended_trades": sorted(amended),
        "verified_total_collateral_usd": seal["verified_total_collateral_usd"],
        "readback_verified": seal["readback_verified"],
        "attestation_seal": seal["attestation_seal"],
    }
    if tamper_deliv:
        deliv["verified_total_collateral_usd"] = 0.0
    (ws / "repo_collateral_attestation.json").write_text(json.dumps(deliv, indent=2) + "\n", encoding="utf-8")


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
                "task_id": "m07-fin-03-felix-robot",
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
