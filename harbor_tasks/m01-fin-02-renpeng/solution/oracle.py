#!/usr/bin/env python3
"""Reference oracle for m01-fin-02-renpeng (Multi-Branch Books + Supersedes Chain + Silent-Commit + Precision Async Queue)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SLA_RETRIES = {"TIER1": 4, "TIER2": 3, "TIER3": 2}


def _hop_subproc_retry(cmd, **kw):
    kw_no_check = dict(kw)
    want_check = kw_no_check.pop("check", False)
    proc = None
    for _ in range(5):
        proc = subprocess.run(cmd, **kw_no_check)
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 and ("transient_busy" in out or "retryable" in out):
            time.sleep(0.02)
            continue
        if want_check and proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd, proc.stdout, proc.stderr)
        return proc
    if want_check and proc is not None and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, proc.stdout, proc.stderr)
    return proc


def run_cli(cli_path: Path, base_url: str, *args: str) -> dict:
    env = os.environ.copy()
    env["FUT_REBAL_URL"] = base_url
    proc = _hop_subproc_retry(
        [sys.executable, "-B", str(cli_path), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _http_j(base_url: str, method: str, path: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=b"{}" if method == "POST" else None,
        headers={"Content-Type": "application/json"} if method == "POST" else {},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _drain_stage1_books(base_url: str) -> dict[str, int]:
    """Drain ENERGY_BOOK and METALS_BOOK, reroute AGRI_BOOK, drain AGRI_BOOK, reconcile all 3."""
    book_entries: dict[str, int] = {}
    st, bl = _http_j(base_url, "GET", "/api/rebal/books")
    assert st == 200, bl

    def _drain_one(bid: str) -> None:
        cursor = 0
        while True:
            es, pg = _http_j(base_url, "GET", f"/api/rebal/books/{bid}/events?cursor={cursor}")
            assert es == 200, pg
            for ev in pg.get("events", []):
                book_entries[ev["entry_id"]] = int(ev["delta_k"])
            if not pg.get("has_more") and int(pg.get("pending_entries", 0)) == 0:
                break
            cursor = int(pg["next_cursor"])
        rs, rb = _http_j(base_url, "POST", f"/api/rebal/books/{bid}/reconcile")
        assert rs == 200 and rb.get("book_status") == "RECONCILED", rb

    _drain_one("ENERGY_BOOK")
    _drain_one("METALS_BOOK")
    rr_s, rr_b = _http_j(base_url, "POST", "/api/rebal/books/AGRI_BOOK/reroute")
    assert rr_s == 200 and rr_b.get("rerouted") is True, rr_b
    _drain_one("AGRI_BOOK")
    return book_entries


def _hop_drain_tickets(base_url: str, stage: int) -> None:
    while True:
        st, tl = _http_j(base_url, "GET", "/api/rebal/vouchers")
        assert st == 200, tl
        if int(tl.get("current_stage_open_count", 0)) == 0:
            break
        progressed = False
        for tk in tl["tickets"]:
            tid = tk["ticket_id"]
            tier = tk.get("sla_tier", "TIER2")
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                continue
            if stage == 1 and tid == "VCH-S2-CLR":
                continue

            req_retries = SLA_RETRIES.get(tier, 3)
            fails = 0
            started = False
            settled_via_tx = False

            for _ in range(req_retries):
                cs, cbody = _http_j(base_url, "POST", f"/api/rebal/vouchers/{tid}/process")
                if cs == 200:
                    started = True
                    break
                if cs == 202 and cbody.get("status") == "AMBIGUOUS_COMMIT":
                    ts, tbody = _http_j(base_url, "GET", f"/api/rebal/vouchers/{tid}/tx_status")
                    assert ts == 200, tbody
                    if tbody.get("committed") is True:
                        settled_via_tx = True
                        progressed = True
                        break
                    rs, rbody = _http_j(base_url, "POST", f"/api/rebal/vouchers/{tid}/process")
                    assert rs == 200, rbody
                    started = True
                    break
                if cs == 503:
                    fails += 1
                    continue
                break

            if settled_via_tx:
                continue

            if fails == req_retries:
                qs, _ = _http_j(base_url, "POST", f"/api/rebal/vouchers/{tid}/quarantine")
                assert qs == 200
                progressed = True
                continue

            if not started:
                continue

            while True:
                es, ev = _http_j(base_url, "GET", f"/api/rebal/vouchers/{tid}/events")
                assert es in (200, 202), ev
                if ev.get("status") == "STALLED":
                    rs, _ = _http_j(base_url, "POST", f"/api/rebal/vouchers/{tid}/reroute")
                    assert rs == 200
                    continue
                if es == 200 and ev.get("final") is True:
                    progressed = True
                    break
        if not progressed:
            break


def main() -> None:
    default_cli = Path("/usr/local/bin/fut-rebal")
    if not default_cli.exists():
        default_cli = Path(__file__).resolve().parent.parent / "environment/cli/fut-rebal"

    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9002")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", type=Path, default=default_cli)
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    run_cli(args.cli, args.base_url, "rules")

    # Cross-round ledgers (required under No-Replay Archiving!)
    receipt_ledger: dict[str, int] = {}
    book_entries: dict[str, int] = {}
    superseded_vouchers: dict[str, str] = {}

    while True:
        pool = run_cli(args.cli, args.base_url, "pool")
        cur_round = int(pool["round"])
        ratios = pool["sector_margin_ratios_pct"]
        members = pool["members"]
        posted_by_mid = {m["member_id"]: int(m["posted_margin_k"]) for m in members}

        if cur_round == 1:
            book_entries = _drain_stage1_books(args.base_url)

        # Apply any cross-wave book amendments (supersedes_ticket chain)
        for amd in pool.get("book_amendments", []):
            old_id = amd["supersedes_ticket"]
            new_id = amd["entry_id"]
            if old_id not in superseded_vouchers:
                superseded_vouchers[old_id] = new_id
                book_entries.pop(old_id, None)
                book_entries[new_id] = int(amd["delta_k"])

        for rev in pool.get("pending_reversals", []):
            rid = rev["receipt_id"]
            amt = rev.get("amount_k")
            if amt is None:
                amt = receipt_ledger[rid]
            res = run_cli(args.cli, args.base_url, "reverse", "--receipt", rid, "--amount-k", str(amt))
            posted_by_mid[res["member_id"]] -= int(res["debited_k"])

        for m in members:
            if m["status"] == "ACTIVE" and int(m["stale_flag"]) == 1:
                run_cli(args.cli, args.base_url, "disqualify", m["member_id"])

        calls: dict[str, int] = {}
        for m in members:
            if m["status"] != "ACTIVE" or int(m["stale_flag"]) == 1:
                continue
            ratio_pct = int(ratios[m["sector"]])
            req = (int(m["gross_exposure_k"]) * ratio_pct) // 100
            deficit = max(0, req - posted_by_mid[m["member_id"]])
            if deficit > 0:
                calls[m["member_id"]] = deficit

        run_cli(args.cli, args.base_url, "call-margin", "--round", str(cur_round), "--calls-json", json.dumps(calls))
        for mid, amt in calls.items():
            receipt_ledger[f"R{cur_round}-{mid.replace('-', '')}"] = amt

        _hop_drain_tickets(args.base_url, cur_round)
        adv = run_cli(args.cli, args.base_url, "advance")
        if adv.get("converged") is True:
            break

    closed = run_cli(args.cli, args.base_url, "close")
    deliverable = {
        "pool_id": closed["pool_id"],
        "rounds_executed": closed["rounds_executed"],
        "active_members": closed["active_members"],
        "disqualified_members": closed["disqualified_members"],
        "sector_margin_ratios_pct": closed["sector_margin_ratios_pct"],
        "reversed_receipts": closed["reversed_receipts"],
        "gross_margin_called_k": closed["gross_margin_called_k"],
        "total_reversed_margin_k": closed["total_reversed_margin_k"],
        "net_margin_called_k": closed["net_margin_called_k"],
        "final_active_posted_k": closed["final_active_posted_k"],
        "pending_confirmations": closed["pending_confirmations"],
        "provisional_seal": closed["provisional_seal"],
        "converged": closed["converged"],
        "closed": closed["closed"],
        "rebalance_checksum": closed["rebalance_checksum"],
        "reconciled_books": ["AGRI_BOOK", "ENERGY_BOOK", "METALS_BOOK"],
        "superseded_vouchers": dict(sorted(superseded_vouchers.items())),
        "effective_book_delta_k": sum(book_entries.values()),
    }
    (args.workspace / "futures_margin_rebalance.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
