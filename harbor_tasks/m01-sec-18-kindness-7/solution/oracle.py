#!/usr/bin/env python3
"""Reference oracle solution using the official vault-audit CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def _cli_cmd() -> list[str]:
    if shutil.which("vault-audit"):
        return ["vault-audit"]
    local_cli = Path(__file__).resolve().parents[1] / "environment" / "public" / "vault_cli.py"
    return [sys.executable, "-B", str(local_cli)]


def _invoke(args: list[str], env: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        _cli_cmd() + args,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    err = json.loads(proc.stderr) if proc.stderr.strip() else {"http_status": 0, "error": "empty_stderr"}
    return int(err.get("http_status", 0)), err


def compute_wave_overdue(
    loans: dict[str, dict[str, Any]],
    keys_meta: dict[str, dict[str, str]],
    directive: dict[str, Any],
    clock_offsets: dict[str, int],
    horizon_min: int,
) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    curr: dict[str, int] = {}
    zone_summary: dict[str, dict[str, int]] = {}
    for lid, rec in sorted(loans.items()):
        zone = keys_meta[rec["key_id"]]["zone"]
        off = int(clock_offsets[rec["cabinet_id"]])
        start = max(0, rec["cab_checkout"] - off)
        end = horizon_min if rec["cab_return"] is None else min(horizon_min, rec["cab_return"] - off)
        held = max(0, end - start)
        grace = int(directive["zone_grace_min"][zone])
        ext = rec["ext"] if rec["dual_sign"] else 0
        penalty = 0 if rec["dual_sign"] else int(directive["single_sign_penalty_min"])
        allowed = max(0, grace + ext - penalty)
        raw = max(0, held - allowed)
        ov = raw if raw >= int(directive["min_reportable_min"]) else 0
        if ov > 0:
            curr[lid] = ov
            zrec = zone_summary.setdefault(
                zone, {"overdue_loan_count": 0, "total_overdue_min": 0, "max_loan_overdue_min": 0}
            )
            zrec["overdue_loan_count"] += 1
            zrec["total_overdue_min"] += ov
            zrec["max_loan_overdue_min"] = max(zrec["max_loan_overdue_min"], ov)
    return curr, zone_summary


def run_oracle(workspace: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    ws = workspace or Path(os.environ.get("VAULT_WORKSPACE") or "/workspace")
    ws.mkdir(parents=True, exist_ok=True)
    run_env = env if env is not None else dict(os.environ)

    status, rules = _invoke(["rules"], run_env)
    assert status == 200, rules
    keys_meta = rules["keys"]

    loans: dict[str, dict[str, Any]] = {}
    acked: set[str] = set()
    prev_overdue: dict[str, int] = {}
    active_tickets: dict[str, str] = {}
    recalled_tickets: dict[str, int] = {}
    last_directive_id = ""

    wave = 1
    while True:
        st, meta = _invoke(["wave-meta", "--wave", str(wave)], run_env)
        assert st == 200, meta
        directive = meta["directive"]
        did = directive["directive_id"]
        last_directive_id = did
        if did not in acked:
            ast, ares = _invoke(["ack-directive", "--directive", did], run_env)
            assert ast == 200, ares
            acked.add(did)

        cursor: str | None = meta["first_cursor"]
        while cursor is not None:
            est, eres = _invoke(["events", "--wave", str(wave), "--cursor", cursor], run_env)
            if est == 503 and eres.get("retryable"):
                est, eres = _invoke(["events", "--wave", str(wave), "--cursor", cursor], run_env)
            assert est == 200, eres
            for ev in eres["events"]:
                lid = ev["loan_id"]
                act = ev["action"]
                if act == "CHECKOUT":
                    loans[lid] = {
                        "key_id": ev["key_id"],
                        "cabinet_id": ev["cabinet_id"],
                        "cab_checkout": int(ev["cab_minute"]),
                        "cab_return": None,
                        "dual_sign": bool(ev["dual_sign"]),
                        "ext": int(ev.get("approved_ext_min", 0)),
                    }
                elif act == "EXTEND":
                    loans[lid]["dual_sign"] = loans[lid]["dual_sign"] or bool(ev["dual_sign"])
                    loans[lid]["ext"] += int(ev.get("approved_ext_min", 0))
                elif act == "RETURN":
                    loans[lid]["cab_return"] = int(ev["cab_minute"])
            cursor = eres["next_cursor"] if eres["has_more"] else None

        curr_overdue, zone_summary = compute_wave_overdue(
            loans, keys_meta, directive, meta["clock_offsets"], int(meta["horizon_min"])
        )
        updates = {k: v for k, v in curr_overdue.items() if prev_overdue.get(k) != v}
        cleared = sorted(k for k in prev_overdue if k not in curr_overdue)
        filing_payload = {
            "directive_id": did,
            "updates": updates,
            "cleared": cleared,
            "zone_summary": zone_summary,
        }

        fst, fres = _invoke(
            ["file-wave", "--wave", str(wave), "--payload", json.dumps(filing_payload)],
            run_env,
        )
        if fst == 504 and fres.get("error") == "ambiguous_commit":
            tx_id = fres["tx_id"]
            tst, tres = _invoke(["filing-status", "--wave", str(wave), "--tx", tx_id], run_env)
            assert tst == 200, tres
            if tres["committed"]:
                fres = tres["filing_result"]
            else:
                fst, fres = _invoke(
                    ["file-wave", "--wave", str(wave), "--payload", json.dumps(filing_payload)],
                    run_env,
                )
                assert fst == 200, fres
        else:
            assert fst == 200, fres

        # Submit recalls for any previously filed loan whose overdue decreased
        for lid in sorted(set(prev_overdue) & (set(cleared) | set(updates))):
            old_v = prev_overdue[lid]
            new_v = curr_overdue.get(lid, 0)
            if new_v < old_v:
                tid = active_tickets[lid]
                diff = old_v - new_v
                rst, rres = _invoke(
                    [
                        "recall",
                        "--ticket",
                        tid,
                        "--withdrawn-min",
                        str(diff),
                        "--reason",
                        "overdue_reduction",
                    ],
                    run_env,
                )
                assert rst == 200, rres
                recalled_tickets[tid] = diff

        for lid, tid in fres["tickets"].items():
            active_tickets[lid] = tid
        for lid in cleared:
            active_tickets.pop(lid, None)
        prev_overdue = curr_overdue

        if meta["final_wave"]:
            finst, finres = _invoke(["finalize"], run_env)
            assert finst == 200, finres
            report = {
                "active_directive": last_directive_id,
                "final_overdue_by_loan": prev_overdue,
                "zone_totals": zone_summary,
                "recalled_tickets": recalled_tickets,
            }
            (ws / "vault_audit_report.json").write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            return report

        advst, advres = _invoke(["advance", "--wave", str(wave)], run_env)
        assert advst == 200, advres
        wave = int(advres["current_wave"])


if __name__ == "__main__":
    run_oracle()
