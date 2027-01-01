#!/usr/bin/env python3
"""Reference oracle for m01-fin-13-dhtaaa123 using official cat-reins Unix-socket CLI."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cli(cli_path: str, sock_path: str, subcmd: list[str]) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, "-B", cli_path, "--sock", sock_path, *subcmd]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    raw = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
    try:
        payload = json.loads(raw) if raw else {}
    except Exception:
        payload = {"raw": raw}
    return proc.returncode, payload


def poll_gate_until_cleared(cli_path: str, sock_path: str, gate_id: str) -> str:
    while True:
        rc, body = run_cli(cli_path, sock_path, ["gate-poll", "--gate", gate_id])
        if rc == 22 or body.get("code") == 202:
            continue
        if rc == 0 and body.get("status") == "STALLED_FEED":
            rrc, rbody = run_cli(cli_path, sock_path, ["gate-reroute", "--gate", gate_id])
            assert rrc == 0, f"gate-reroute failed: {rbody}"
            continue
        assert rc == 0 and body.get("status") == "CLEARED", f"unexpected gate-poll: rc={rc} body={body}"
        token = str(body.get("clearance_token") or "")
        assert token, f"missing clearance_token: {body}"
        return token


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/cat-reins")
    ap.add_argument("--sock", default="/run/cat_reins/dispatch.sock")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    rc, prog = run_cli(args.cli, args.sock, ["status"])
    assert rc == 0, f"status failed: {prog}"
    rc, tr = run_cli(args.cli, args.sock, ["treaties"])
    assert rc == 0, f"treaties failed: {tr}"

    voucher_ledger: dict[str, int] = {}
    last_token = ""

    while True:
        cur_wave = int(prog["current_wave"])
        gate_id = str(prog["active_gate_id"])
        token = poll_gate_until_cleared(args.cli, args.sock, gate_id)
        last_token = token

        rc, nt = run_cli(args.cli, args.sock, ["notices"])
        assert rc == 0, f"notices failed: {nt}"

        for cb in nt.get("clawbacks", []):
            voucher_ledger[cb["voucher_id"]] = int(cb["clawback_usd"])

        for rec in nt.get("recalls", []):
            if rec["status"] == "PENDING":
                vid = rec["recall_voucher_id"]
                hist_amt = voucher_ledger[vid]
                rrc, rbody = run_cli(
                    args.cli,
                    args.sock,
                    ["reverse", "--voucher", vid, "--amount-usd", str(hist_amt), "--token", token],
                )
                assert rrc == 0 and rbody.get("reversed_usd") == hist_amt, f"reverse failed: {rbody}"

        for cb in nt.get("clawbacks", []):
            if cb["status"] == "PENDING":
                crc, cbody = run_cli(
                    args.cli,
                    args.sock,
                    [
                        "clawback",
                        "--voucher", cb["voucher_id"],
                        "--treaty", cb["treaty_id"],
                        "--wave", str(cur_wave),
                        "--token", token,
                    ],
                )
                assert crc == 0 and cbody.get("clawback_usd") == cb["clawback_usd"], f"clawback failed: {cbody}"

        for tu in nt.get("topup_directives", []):
            if tu["status"] == "PENDING":
                trc, tbody = run_cli(
                    args.cli,
                    args.sock,
                    [
                        "topup",
                        "--treaty", tu["treaty_id"],
                        "--amount-usd", str(tu["amount_usd"]),
                        "--wave", str(cur_wave),
                        "--token", token,
                    ],
                )
                assert trc == 0 and tbody.get("topup_usd") == tu["amount_usd"], f"topup failed: {tbody}"

        for rt in nt.get("retro_tickets", []):
            if rt["status"] == "OPEN":
                sla = int(rt["sla_retries"])
                tid = rt["ticket_id"]
                for _ in range(sla):
                    frc, fbody = run_cli(args.cli, args.sock, ["retro-confirm", "--ticket", tid])
                    assert frc == 53 and fbody.get("code") == 503, f"expected 503 on retro-confirm: {fbody}"
                qrc, qbody = run_cli(
                    args.cli,
                    args.sock,
                    ["retro-quarantine", "--ticket", tid, "--token", token],
                )
                assert qrc == 0 and qbody.get("status") == "QUARANTINED", f"quarantine failed: {qbody}"

        while True:
            arc, abody = run_cli(args.cli, args.sock, ["advance", "--token", token])
            if arc == 53 and abody.get("code") == 503:
                continue
            assert arc == 0, f"advance failed: {abody}"
            break

        if abody.get("converged") is True:
            break

        prog = {
            "current_wave": int(abody["advanced_to_wave"]),
            "active_gate_id": str(abody["next_gate_id"]),
        }

    rc, chk = run_cli(args.cli, args.sock, ["check"])
    assert rc == 0 and chk.get("ready_to_close") is True, f"check failed: {chk}"

    rc, closing = run_cli(args.cli, args.sock, ["close", "--token", last_token])
    assert rc == 0 and closing.get("converged") is True and not closing.get("provisional"), f"close failed: {closing}"

    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "cat_reins_settlement.json").write_text(
        json.dumps(closing, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
