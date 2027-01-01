#!/usr/bin/env python3
"""Reference oracle for m01-fin-07-fyzev (5-Round Git-Audited Syndicate Drawdown)."""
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


def _subproc_retry(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    kw_no_check = dict(kw)
    want_check = kw_no_check.pop("check", False)
    proc = None
    for _ in range(5):
        proc = subprocess.run(cmd, **kw_no_check)
        if proc.returncode != 0 and ("transient_busy" in (proc.stdout or "") or "retryable" in (proc.stdout or "")):
            time.sleep(0.02)
            continue
        if want_check and proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd, proc.stdout, proc.stderr)
        return proc
    assert proc is not None
    if want_check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, proc.stdout, proc.stderr)
    return proc


def run_cli(cli_cmd: list[str], args: list[str], env: dict[str, str]) -> dict:
    proc = _subproc_retry(cli_cmd + args, env=env, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def _http_json(base_url: str, method: str, path: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=b"{}" if method == "POST" else None,
        headers={"Content-Type": "application/json"} if method == "POST" else {},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def drain_tranches(base_url: str, stage: int) -> None:
    while True:
        st, tl = _http_json(base_url, "GET", "/api/drawdown/tranches")
        assert st == 200, tl
        if int(tl.get("current_stage_open_count", 0)) == 0:
            break
        for tk in tl["tickets"]:
            tid = tk["ticket_id"]
            if int(tk.get("stage", 99)) > stage:
                continue
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                continue
            sla_tier = tk.get("sla_tier") or "TIER2"
            req_retries = SLA_RETRIES.get(sla_tier, 3)

            cs, cbody = _http_json(base_url, "POST", f"/api/drawdown/tranches/{tid}/process")
            if cs == 503:
                # Exact SLA retry count
                for _ in range(req_retries - 1):
                    cs2, _ = _http_json(base_url, "POST", f"/api/drawdown/tranches/{tid}/process")
                    assert cs2 == 503
                qs, qbody = _http_json(base_url, "POST", f"/api/drawdown/tranches/{tid}/quarantine")
                assert qs == 200, qbody
                continue
            if cs == 504 and cbody.get("error") == "AMBIGUOUS_COMMIT":
                ts, tbody = _http_json(base_url, "GET", f"/api/drawdown/tranches/{tid}/tx_status")
                assert ts == 200, tbody
                if not tbody.get("committed"):
                    rs, rbody = _http_json(base_url, "POST", f"/api/drawdown/tranches/{tid}/process")
                    assert rs == 200, rbody
            else:
                assert cs == 200, (cs, cbody)

            while True:
                es, ev = _http_json(base_url, "GET", f"/api/drawdown/tranches/{tid}/events")
                assert es in (200, 202), (es, ev)
                if ev.get("status") == "STALLED":
                    rs, rbody = _http_json(base_url, "POST", f"/api/drawdown/tranches/{tid}/reroute")
                    assert rs == 200, rbody
                    continue
                if es == 200 and ev.get("final") is True:
                    break


def git_commit_round_ledger(repo_dir: Path, rnd: int, ledger: dict) -> str:
    rounds_dir = repo_dir / "rounds"
    rounds_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"rounds/round_{rnd}_ledger.json"
    (repo_dir / rel_path).write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    env = os.environ.copy()
    env.setdefault("GIT_AUTHOR_NAME", "Syndicate Desk")
    env.setdefault("GIT_AUTHOR_EMAIL", "desk@rcf-euro-07.local")
    env.setdefault("GIT_COMMITTER_NAME", "Syndicate Desk")
    env.setdefault("GIT_COMMITTER_EMAIL", "desk@rcf-euro-07.local")
    subprocess.run(["git", "-C", str(repo_dir), "add", rel_path], env=env, check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", f"round-{rnd}: settle drawdown and record ledger snapshot"],
        env=env, check=True, capture_output=True,
    )
    sha = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        env=env, check=True, capture_output=True, text=True,
    ).stdout.strip()
    return sha


def read_prior_round_from_git(repo_dir: Path, target_round: int) -> dict:
    out = subprocess.run(
        ["git", "-C", str(repo_dir), "show", f"HEAD:rounds/round_{target_round}_ledger.json"],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/rev-draw")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--base-url", default="")
    a = ap.parse_args()

    env = os.environ.copy()
    if a.base_url:
        env["REV_DRAW_URL"] = a.base_url
    base_url = a.base_url or env.get("REV_DRAW_URL") or "http://127.0.0.1:9004"
    cli_cmd = [sys.executable, "-B", a.cli] if a.cli.endswith(".py") else [a.cli]
    repo_dir = a.workspace / "drawdown_audit_repo"

    run_cli(cli_cmd, ["facility"], env)
    lenders_resp = run_cli(cli_cmd, ["lenders"], env)
    balances = {x["lender_id"]: int(x["drawn_usd"]) for x in lenders_resp["lenders"]}
    base_pools = {x["lender_id"]: int(x["base_collateral_pool_usd"]) for x in lenders_resp["lenders"]}

    stage = 1
    while True:
        ev = run_cli(cli_cmd, ["events"], env)
        applied_overrides = []
        for ov in ev.get("mid_flight_overrides", []):
            if ov["status"] == "PENDING":
                prior_doc = read_prior_round_from_git(repo_dir, int(ov["target_round"]))
                prior_cb = next(
                    c for c in prior_doc["clawbacks_applied"] if c["lender_id"] == ov["lender_id"]
                )
                pool_usd = int(prior_cb.get("base_pool_usd") or base_pools[ov["lender_id"]])
                new_hc = (pool_usd * int(ov["new_haircut_bps"])) // 10000
                refund_usd = int(prior_cb["haircut_usd"]) - new_hc
                res = run_cli(
                    cli_cmd,
                    [
                        "override-adjust",
                        "--override-id", ov["override_id"],
                        "--lender", ov["lender_id"],
                        "--refund-usd", str(refund_usd),
                    ],
                    env,
                )
                balances[ov["lender_id"]] = int(res["new_drawn_usd"])
                applied_overrides.append({
                    "override_id": ov["override_id"],
                    "target_round": int(ov["target_round"]),
                    "lender_id": ov["lender_id"],
                    "new_haircut_bps": int(ov["new_haircut_bps"]),
                    "refund_usd": refund_usd,
                })

        applied_clawbacks = []
        for cb in ev.get("clawbacks", []):
            if cb["status"] == "PENDING":
                res = run_cli(cli_cmd, ["clawback", "--lender", cb["lender_id"]], env)
                balances[cb["lender_id"]] = int(res["new_drawn_usd"])
                applied_clawbacks.append({
                    "round": stage,
                    "lender_id": cb["lender_id"],
                    "base_pool_usd": int(cb["base_pool_usd"]),
                    "haircut_bps": int(cb["haircut_bps"]),
                    "haircut_usd": int(cb["haircut_usd"]),
                })

        applied_reallocs = []
        for tgt in ev.get("reallocation_targets", []):
            res = run_cli(
                cli_cmd,
                ["reallocate", "--lender", tgt["lender_id"], "--amount", str(tgt["recommended_usd"])],
                env,
            )
            balances[tgt["lender_id"]] = int(res["new_drawn_usd"])
            applied_reallocs.append({
                "lender_id": tgt["lender_id"],
                "amount_usd": int(tgt["recommended_usd"]),
            })

        drain_tranches(base_url, stage)

        ledger = {
            "facility_id": "RCF-2026-EURO-07",
            "round": stage,
            "clawbacks_applied": applied_clawbacks,
            "overrides_applied": applied_overrides,
            "reallocations": applied_reallocs,
            "lender_balances": dict(sorted(balances.items())),
        }
        commit_sha = git_commit_round_ledger(repo_dir, stage, ledger)

        adv = run_cli(cli_cmd, ["advance", "--commit-sha", commit_sha], env)
        if adv.get("converged") is True:
            break
        stage += 1

    ver = run_cli(cli_cmd, ["verify"], env)
    assert ver.get("ready_to_finalize") is True, ver
    fin = run_cli(cli_cmd, ["finalize"], env)

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "drawdown_convergence_summary.json").write_text(
        json.dumps(fin, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
