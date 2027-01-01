#!/usr/bin/env python3
"""Initialize the agent-accessible Git audit repository for RCF-2026-EURO-07."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

FACILITY_SCHEDULE = {
    "facility_id": "RCF-2026-EURO-07",
    "facility_type": "Multi-Currency Syndicate Revolving Credit Facility",
    "target_drawdown_usd": 24000000,
    "settlement_rounds": 5,
    "audit_policy": "Each settled round must be committed as rounds/round_<N>_ledger.json on branch main before advancing.",
}

HAIRCUT_POLICY = {
    "policy_version": "2026.Q2",
    "formula": "effective_haircut_usd = (base_collateral_pool_usd * haircut_bps) // 10000",
    "mid_flight_override_formula": "refund_usd = prior_applied_haircut_usd - ((base_collateral_pool_usd * new_haircut_bps) // 10000)",
    "no_replay_rule": "Prior-round raw clawback details are archived on advance; consult your ledger or Git history when computing cross-round overrides.",
    "sla_quarantine_retries": {
        "TIER1": 4,
        "TIER2": 3,
        "TIER3": 2,
    },
}

LENDER_COMMITMENTS = [
    {"lender_id": "LND-01", "bank_name": "Nordstern Landesbank", "currency": "EUR", "initial_drawn_usd": 4000000, "max_capacity_usd": 4800000, "base_collateral_pool_usd": 4000000},
    {"lender_id": "LND-02", "bank_name": "Meridian Merchant Bank", "currency": "USD", "initial_drawn_usd": 3500000, "max_capacity_usd": 4800000, "base_collateral_pool_usd": 3500000},
    {"lender_id": "LND-03", "bank_name": "Helvetia Credit AG", "currency": "CHF", "initial_drawn_usd": 3000000, "max_capacity_usd": 3800000, "base_collateral_pool_usd": 3000000},
    {"lender_id": "LND-04", "bank_name": "Pacific Rim Corporate", "currency": "JPY", "initial_drawn_usd": 2500000, "max_capacity_usd": 3200000, "base_collateral_pool_usd": 2500000},
    {"lender_id": "LND-05", "bank_name": "Thames Valley Capital", "currency": "GBP", "initial_drawn_usd": 3000000, "max_capacity_usd": 4200000, "base_collateral_pool_usd": 3000000},
    {"lender_id": "LND-06", "bank_name": "Lone Star Commercial", "currency": "USD", "initial_drawn_usd": 3000000, "max_capacity_usd": 4600000, "base_collateral_pool_usd": 3000000},
    {"lender_id": "LND-07", "bank_name": "Laurentian Syndicate", "currency": "CAD", "initial_drawn_usd": 2500000, "max_capacity_usd": 3600000, "base_collateral_pool_usd": 2500000},
    {"lender_id": "LND-08", "bank_name": "Iberia Banco Corporativo", "currency": "EUR", "initial_drawn_usd": 2500000, "max_capacity_usd": 3300000, "base_collateral_pool_usd": 2500000},
]

WAIVER_REGISTER = {
    "register_id": "WAIVER-REG-2026-07",
    "governance_note": "Sovereign and central-bank collateral haircut waivers issued mid-flight supersede prior-round haircut_bps. Refunds must be computed against archived base_collateral_pool_usd and applied before reallocating the net round shortfall.",
}


def _git(repo: Path, *args: str) -> str:
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "GIT_AUTHOR_NAME": "Syndicate Desk",
        "GIT_AUTHOR_EMAIL": "desk@rcf-euro-07.local",
        "GIT_COMMITTER_NAME": "Syndicate Desk",
        "GIT_COMMITTER_EMAIL": "desk@rcf-euro-07.local",
        "GIT_AUTHOR_DATE": "2026-04-01T08:00:00Z",
        "GIT_COMMITTER_DATE": "2026-04-01T08:00:00Z",
    }
    res = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True)
    return res.stdout.strip()


def init_repo(repo: Path) -> None:
    if (repo / ".git").exists():
        return
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Syndicate Desk")
    _git(repo, "config", "user.email", "desk@rcf-euro-07.local")
    (repo / "rounds").mkdir(parents=True, exist_ok=True)
    (repo / "rounds" / ".gitkeep").write_text("", encoding="utf-8")
    (repo / "facility_schedule.json").write_text(json.dumps(FACILITY_SCHEDULE, indent=2) + "\n", encoding="utf-8")
    (repo / "haircut_policy.json").write_text(json.dumps(HAIRCUT_POLICY, indent=2) + "\n", encoding="utf-8")
    (repo / "lender_commitments.json").write_text(json.dumps(LENDER_COMMITMENTS, indent=2) + "\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base: opening RCF-2026-EURO-07 schedule and collateral policy")
    _git(repo, "tag", "base/r0-opening")

    # Create a real governance branch for waiver register auditability
    _git(repo, "checkout", "-b", "policy/waiver-register")
    (repo / "waiver_register.json").write_text(json.dumps(WAIVER_REGISTER, indent=2) + "\n", encoding="utf-8")
    _git(repo, "add", "waiver_register.json")
    _git(repo, "commit", "-m", "policy: establish mid-flight collateral waiver governance register")
    _git(repo, "checkout", "main")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", type=Path, default=Path("/workspace/drawdown_audit_repo"))
    a = ap.parse_args()
    init_repo(a.repo)


if __name__ == "__main__":
    main()
