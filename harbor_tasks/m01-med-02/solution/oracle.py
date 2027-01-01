#!/usr/bin/env python3
"""Reference oracle for m01-med-02 (4-stage multi-lab clinical organ match & convergence loop)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def run_cli_raw(cli_cmd: list[str], args: list[str], env: dict[str, str]) -> tuple[int, dict]:
    proc = subprocess.run(cli_cmd + args, env=env, capture_output=True, text=True)
    body = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return proc.returncode, body


def run_cli(cli_cmd: list[str], args: list[str], env: dict[str, str]) -> dict:
    for _ in range(4):
        rc, body = run_cli_raw(cli_cmd, args, env)
        if rc == 0:
            return body
        if body.get("error") == "transient_busy" or body.get("retryable") is True:
            time.sleep(0.02)
            continue
        raise RuntimeError(f"CLI failed ({rc}) for {args}: {body}")
    raise RuntimeError(f"CLI retries exhausted for {args}")


def drain_lab(cli_cmd: list[str], env: dict[str, str], lab_id: str, lab_entries: dict[str, int]) -> None:
    cursor = 0
    cnt = 0
    score_sum = 0
    while True:
        page = run_cli(cli_cmd, ["lab-feed", "--lab", lab_id, "--cursor", str(cursor)], env)
        for ent in page.get("entries", []):
            eid = str(ent["entry_id"])
            sc = int(ent["hla_score"])
            lab_entries[eid] = sc
            cnt += 1
            score_sum += sc
        if not page.get("has_more"):
            break
        cursor = int(page["next_cursor"])
    run_cli(
        cli_cmd,
        ["lab-ack", "--lab", lab_id, "--entry-count", str(cnt), "--checksum-score", str(score_sum)],
        env,
    )


def drain_rechecks(cli_cmd: list[str], env: dict[str, str], current_round: int) -> None:
    while True:
        listing = run_cli(cli_cmd, ["rechecks"], env)
        open_tickets = [
            t
            for t in listing.get("tickets", [])
            if int(t["stage"]) == current_round and t["status"] not in ("SETTLED", "QUARANTINED")
        ]
        if not open_tickets:
            break
        spawned_any = False
        for tk in open_tickets:
            tid = tk["ticket_id"]
            sla = tk.get("sla_tier", "STANDARD")
            req_retries = 3 if sla == "CRITICAL" else 2
            rc, resp = run_cli_raw(cli_cmd, ["recheck-process", "--ticket", tid], env)
            if rc != 0:
                if resp.get("http_status") == 503:
                    fails = 1
                    while fails < req_retries:
                        rc2, resp2 = run_cli_raw(cli_cmd, ["recheck-process", "--ticket", tid], env)
                        assert rc2 != 0 and resp2.get("http_status") == 503, resp2
                        fails += 1
                    run_cli(cli_cmd, ["recheck-quarantine", "--ticket", tid], env)
                    continue
                if resp.get("http_status") == 504 or resp.get("error") == "AMBIGUOUS_COMMIT":
                    tx = run_cli(cli_cmd, ["recheck-tx-status", "--ticket", tid], env)
                    if not tx.get("committed"):
                        run_cli(cli_cmd, ["recheck-process", "--ticket", tid], env)
                else:
                    raise RuntimeError(f"Unexpected recheck-process error for {tid}: {resp}")

            while True:
                ev = run_cli(cli_cmd, ["recheck-events", "--ticket", tid], env)
                if ev.get("status") == "STALLED":
                    run_cli(cli_cmd, ["recheck-reroute", "--ticket", tid], env)
                    continue
                if ev.get("final") is True:
                    if ev.get("spawned_ticket"):
                        spawned_any = True
                    break
        if not spawned_any:
            break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/organ-loop")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--base-url", default="")
    a = ap.parse_args()

    env = os.environ.copy()
    if a.base_url:
        env["ORGAN_LOOP_URL"] = a.base_url

    cli_cmd = [sys.executable, "-B", a.cli] if a.cli.endswith(".py") else [a.cli]

    # Phase A: Intake
    run_cli(cli_cmd, ["rules"], env)
    info = run_cli(cli_cmd, ["match-info"], env)
    run_cli(cli_cmd, ["centers"], env)

    # Phase B: Stage 1 Multi-Lab Branch Convergence
    lab_entries: dict[str, int] = {}
    reconciled_labs: set[str] = set()
    labs_resp = run_cli(cli_cmd, ["labs"], env)
    blocked_labs = [x["lab_id"] for x in labs_resp["labs"] if x["status"] == "BLOCKED_PREREQ"]
    open_labs = [x["lab_id"] for x in labs_resp["labs"] if x["status"] == "OPEN"]
    for lid in open_labs:
        drain_lab(cli_cmd, env, lid, lab_entries)
        reconciled_labs.add(lid)
    for lid in blocked_labs:
        run_cli(cli_cmd, ["lab-reroute", "--lab", lid, "--lane", "BACKUP-HLA-LANE"], env)
        drain_lab(cli_cmd, env, lid, lab_entries)
        reconciled_labs.add(lid)

    # Phase C: 4-Round Match Convergence Loop
    token_ledger: dict[tuple[int, str], str] = {}
    revoked_tokens: list[str] = []

    while True:
        rnd = int(info["current_round"])
        for amd in info.get("lab_amendments", []):
            eid = str(amd["supersedes_entry_id"])
            lab_entries[eid] = int(amd["new_hla_score"])

        for rec in info.get("pending_recalls", []):
            if rec.get("status") != "PENDING_REVOKE":
                continue
            oid = str(rec["organ_id"])
            issued_r = int(rec["issued_round"])
            tok = token_ledger[(issued_r, oid)]
            run_cli(cli_cmd, ["revoke-allocation", "--organ", oid, "--token", tok], env)
            revoked_tokens.append(tok)
            cas = run_cli(
                cli_cmd,
                [
                    "cascade",
                    "--organ",
                    oid,
                    "--center",
                    rec["reoffer_center"],
                    "--candidate",
                    rec["reoffer_candidate"],
                ],
                env,
            )
            token_ledger[(rnd, oid)] = str(cas["allocation_token"])

        dec = run_cli(cli_cmd, ["declines"], env)
        pending = [d for d in dec["declines"] if d["status"] == "PENDING_DECLINE"]
        for d in pending:
            run_cli(cli_cmd, ["record-decline", "--organ", d["organ_id"]], env)
        for d in pending:
            cas = run_cli(
                cli_cmd,
                [
                    "cascade",
                    "--organ",
                    d["organ_id"],
                    "--center",
                    d["next_center"],
                    "--candidate",
                    d["next_candidate"],
                ],
                env,
            )
            token_ledger[(rnd, d["organ_id"])] = str(cas["allocation_token"])

        drain_rechecks(cli_cmd, env, rnd)
        adv = run_cli(cli_cmd, ["advance"], env)
        if adv.get("converged") is True:
            break
        info = run_cli(cli_cmd, ["match-info"], env)

    # Phase D: Verify & Lock
    ver = run_cli(cli_cmd, ["verify-match"], env)
    assert ver.get("ready_to_lock") is True, ver
    locked = run_cli(cli_cmd, ["lock-allocation"], env)

    manifest = {
        "match_run_id": locked["match_run_id"],
        "rounds_completed": locked["rounds_completed"],
        "total_organs": locked["total_organs"],
        "declines_processed": locked["declines_processed"],
        "revoked_tokens": sorted(revoked_tokens),
        "reconciled_labs": sorted(reconciled_labs),
        "effective_lab_entry_count": len(lab_entries),
        "effective_hla_score_sum": sum(lab_entries.values()),
        "final_assignments": locked["final_assignments"],
        "converged": locked["converged"],
        "allocation_digest": locked["allocation_digest"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "organ_allocation_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
