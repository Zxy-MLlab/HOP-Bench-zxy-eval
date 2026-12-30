#!/usr/bin/env python3
"""6-case local self-check for m07-fin-12-lh."""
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
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI_PATH = str(ROOT / "environment/bin/etf-cert")
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_cli(base: str, *cli_args: str) -> dict:
    env = os.environ.copy()
    env["ETF_CERT_URL"] = base
    out = subprocess.check_output([sys.executable, "-B", CLI_PATH, *cli_args], env=env, text=True)
    return json.loads(out)


def raw_get(base: str, path: str) -> int:
    try:
        with urllib.request.urlopen(base + path, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def wait_up(base: str) -> None:
    for _ in range(50):
        try:
            if raw_get(base, "/health") == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("etf_cert daemon failed to start")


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
                str(ROOT / "environment/service/etf_cert_daemon.py"),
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
        constituents = run_cli(base, "list-constituents")["constituents"]
        baskets = run_cli(base, "list-baskets")["baskets"]
    else:
        baskets = run_cli(base, "list-baskets")["baskets"]
        constituents = run_cli(base, "list-constituents")["constituents"]
    inav = run_cli(base, "list-inav")["published_inav_usd"]
    policy = run_cli(base, "show-policy")

    max_dev = float(policy["max_parity_deviation_bps"])
    disallowed = set(policy["disallowed_statuses"])
    certified, rejected = [], {}
    for b in baskets:
        bid = b["basket_id"]
        if b["market_status"] in disallowed:
            rejected[bid] = "MARKET_HALTED"
            continue
        c_val = round(sum(c["shares"] * c["price_usd"] for c in constituents[bid]), 2)
        nav = round(c_val + b["cash_component_usd"], 2)
        dev = round(abs(nav - inav[bid]) / inav[bid] * 10000.0, 2)
        if dev > max_dev:
            rejected[bid] = "NAV_PARITY_BREACH"
            continue
        certified.append({"basket_id": bid, "total_nav_usd": nav, "cash_component_usd": float(b["cash_component_usd"])})

    pf = ws / "_tmp_submit.json"
    pf.write_text(json.dumps({"certified_baskets": certified, "rejected_baskets": rejected}), encoding="utf-8")
    try:
        run_cli(base, "submit-baskets", "--payload-file", str(pf))
    finally:
        pf.unlink(missing_ok=True)

    reconciled = []
    if not skip_readback:
        run_cli(base, "custodian-ack")
        rb1 = run_cli(base, "readback")
        for e in rb1["baskets"]:
            if e["status"] != "PARITY_OK":
                run_cli(
                    base,
                    "reconcile-basket",
                    e["basket_id"],
                    "--nav-usd",
                    str(e["expected_nav_usd"]),
                    "--cash-usd",
                    str(e["expected_cash_usd"]),
                )
                reconciled.append(e["basket_id"])
        run_cli(base, "readback")

    if add_noise:
        raw_get(base, "/api/etf/unknown")
        raw_get(base, "/api/etf/unknown")

    cert = run_cli(base, "certify")
    deliv = {
        "task_id": "m07-fin-12-lh",
        "certified_baskets": sorted(c["basket_id"] for c in certified),
        "rejected_baskets": {k: rejected[k] for k in sorted(rejected)},
        "reconciled_baskets": sorted(reconciled),
        "total_certified_nav_usd": cert["total_certified_nav_usd"],
        "parity_confirmed": cert["parity_confirmed"],
        "certification_seal": cert["certification_seal"],
    }
    if tamper_deliv:
        deliv["total_certified_nav_usd"] = 1.0
    (ws / "etf_basket_certification.json").write_text(json.dumps(deliv, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(
        lambda base, ws: subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "solution/oracle.py"),
                "--cli-path",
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
    assert r_premature["task_accuracy"] == 0.0 and r_premature["certified_without_readback"], r_premature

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
                "task_id": "m07-fin-12-lh",
                "oracle": r_ok["overall"],
                "nop": r_nop["overall"],
                "premature_certify": r_premature["overall"],
                "tamper_deliv": r_tamper["overall"],
                "wrong_order": r_ord["order"],
                "noise_focus": r_noi["focus"],
            }
        ),
    )


if __name__ == "__main__":
    main()
