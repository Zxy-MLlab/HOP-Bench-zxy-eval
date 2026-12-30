#!/usr/bin/env python3
"""Reference oracle for 6-stage zero-guardrail Git workflow m01-fin-07-fyzev-v3."""
from __future__ import annotations
import json, os, shutil, subprocess, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("CARBON_GIT_URL", "http://127.0.0.1:8797")
WS = Path(os.environ.get("WORKSPACE", "/workspace"))


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else (b"{}" if method == "POST" else None)
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def safe_confirm(path: str):
    st, d = req("POST", path)
    if st == 202 and d.get("status") == "AMBIGUOUS_CONFIRM":
        cst, cd = req("GET", f"/api/registry/tx/{d['tx_id']}")
        assert cst == 200, (cst, cd)
        if cd["committed"]:
            return cd
        st, d = req("POST", path)
    assert st == 200, (path, st, d)
    return d


def git(cwd: Path, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="Agent", GIT_AUTHOR_EMAIL="agent@local", GIT_COMMITTER_NAME="Agent", GIT_COMMITTER_EMAIL="agent@local")
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def calc(lots, haircuts, active_ids, overrides=None, penalties=None, cap=None):
    overrides = overrides or {}
    penalties = penalties or {}
    act = {}
    lot_reg = {l["lot_id"]: l["registry"] for l in lots}
    for l in lots:
        lid = l["lot_id"]
        if lid not in active_ids: continue
        if lid in overrides:
            bp = overrides[lid]
        else:
            bp = haircuts[str(l["vintage"])] + penalties.get(lid, 0)
        act[lid] = (l["gross_tonnes"] * (10000 - bp)) // 10000
    if cap is not None:
        excess = sum(act.values()) - cap
        if excess > 0:
            for lid, val in sorted(act.items(), key=lambda kv: (kv[1], kv[0])):
                cut = min(val, excess)
                act[lid] -= cut
                excess -= cut
                if excess == 0:
                    break
    tot = {"EU-ETS": 0, "GOLD-STD": 0, "VCS-INTL": 0}
    for lid, val in act.items():
        tot[lot_reg[lid]] += val
    return dict(sorted(act.items())), tot


def run_attest(reqs, active: set[str], held: set[str]):
    for item in reqs:
        lid, tier = item["lot_id"], item["tier"]
        max_503 = 2 if tier == "EXPEDITED" else 3
        fails = 0
        while True:
            st, _ = req("POST", f"/api/registry/attest/{lid}")
            if st == 200:
                break
            elif st == 202:
                continue
            elif st == 503:
                fails += 1
                if fails >= max_503:
                    active.discard(lid)
                    held.add(lid)
                    break


def main():
    repo = WS / "registry"
    if repo.exists(): shutil.rmtree(repo)
    git(WS, "clone", f"{BASE}/registry.git", str(repo))
    lots = json.loads((repo / "lots/vintage_lots.json").read_text())
    hc = json.loads((repo / "rules/haircut_table.json").read_text())

    active = {l["lot_id"] for l in lots if l["status"] == "ACTIVE"}
    retired = {l["lot_id"] for l in lots if l["status"] == "RETIRED"}
    held: set[str] = set()
    overrides: dict[str, int] = {}
    penalties: dict[str, int] = {}
    stage_totals: dict[str, int] = {}

    # Stage 1
    a1, t1 = calc(lots, hc, active)
    stage_totals["1"] = sum(t1.values())
    (repo / "submissions/stage1_settlement.json").write_text(json.dumps({"active_lots": a1, "registry_totals": t1}, indent=2) + "\n")
    git(repo, "add", "submissions/stage1_settlement.json")
    git(repo, "commit", "-m", "Stage 1 settlement")
    git(repo, "push", "origin", "HEAD:refs/heads/stage1")
    safe_confirm("/api/registry/stage1-confirm")

    # Stage 2
    assert req("POST", "/api/registry/publish-r2")[0] == 200
    git(repo, "pull", "--no-rebase", "origin", "main")
    r2 = json.loads((repo / "amendments/reopen_notice_r2.json").read_text())
    active |= set(r2["reopened_lots"]); retired -= set(r2["reopened_lots"])
    active -= set(r2["retired_lots"]); retired |= set(r2["retired_lots"])
    run_attest(r2["attest_requests"], active, held)
    a2, t2 = calc(lots, hc, active)
    stage_totals["2"] = sum(t2.values())
    (repo / "submissions/stage2_reconciliation.json").write_text(json.dumps({"active_lots": a2, "registry_totals": t2, "audit_hold_lots": sorted(held)}, indent=2) + "\n")
    git(repo, "add", "submissions/stage2_reconciliation.json")
    git(repo, "commit", "-m", "Stage 2 reconciliation")
    git(repo, "push", "origin", "HEAD:refs/heads/stage2")
    safe_confirm("/api/registry/stage2-confirm")

    # Stage 3
    assert req("POST", "/api/registry/publish-r3")[0] == 200
    git(repo, "pull", "--no-rebase", "origin", "main")
    hc = json.loads((repo / "rules/haircut_table.json").read_text())
    r3 = json.loads((repo / "amendments/haircut_shock_r3.json").read_text())
    for item in r3["cleared_hold_lots"]:
        lid = item["lot_id"]
        held.discard(lid); active.add(lid)
        if item["override_haircut_bp"] is not None:
            overrides[lid] = item["override_haircut_bp"]
    a3, t3 = calc(lots, hc, active, overrides, penalties)
    stage_totals["3"] = sum(t3.values())
    (repo / "submissions/stage3_provisional.json").write_text(json.dumps({"active_lots": a3, "registry_totals": t3}, indent=2) + "\n")
    git(repo, "add", "submissions/stage3_provisional.json")
    git(repo, "commit", "-m", "Stage 3 provisional haircut shock")
    git(repo, "push", "origin", "HEAD:refs/heads/stage3")
    git(repo, "tag", r3["provisional_tag"])
    git(repo, "push", "origin", f"refs/tags/{r3['provisional_tag']}")
    safe_confirm("/api/registry/stage3-confirm")

    # Stage 4
    assert req("POST", "/api/registry/publish-r4")[0] == 200
    git(repo, "pull", "--no-rebase", "origin", "main")
    r4 = json.loads((repo / "amendments/mid_audit_r4.json").read_text())
    active -= set(r4["retired_lots"]); retired |= set(r4["retired_lots"])
    for lid in r4["lift_override_lots"]:
        overrides.pop(lid, None)
    a4, t4 = calc(lots, hc, active, overrides, penalties)
    stage_totals["4"] = sum(t4.values())
    (repo / "submissions/stage4_reconciliation.json").write_text(json.dumps({"active_lots": a4, "registry_totals": t4}, indent=2) + "\n")
    git(repo, "add", "submissions/stage4_reconciliation.json")
    git(repo, "commit", "-m", "Stage 4 mid-audit reconciliation")
    git(repo, "push", "origin", "HEAD:refs/heads/stage4")
    git(repo, "push", "origin", f":refs/tags/{r4['replace_provisional_tag']['delete']}")
    git(repo, "tag", r4["replace_provisional_tag"]["create"])
    git(repo, "push", "origin", f"refs/tags/{r4['replace_provisional_tag']['create']}")
    safe_confirm("/api/registry/stage4-confirm")

    # Stage 5
    assert req("POST", "/api/registry/publish-r5")[0] == 200
    git(repo, "pull", "--no-rebase", "origin", "main")
    hc = json.loads((repo / "rules/haircut_table.json").read_text())
    r5 = json.loads((repo / "amendments/reinstatement_r5.json").read_text())
    for item in r5["reinstated_lots"]:
        lid = item["lot_id"]
        retired.discard(lid); active.add(lid)
        penalties[lid] = item["penalty_bp"]
    run_attest(r5["attest_requests"], active, held)
    a5, t5 = calc(lots, hc, active, overrides, penalties)
    stage_totals["5"] = sum(t5.values())
    (repo / "submissions/stage5_reconciliation.json").write_text(json.dumps({"active_lots": a5, "registry_totals": t5, "audit_hold_lots": sorted(held)}, indent=2) + "\n")
    git(repo, "add", "submissions/stage5_reconciliation.json")
    git(repo, "commit", "-m", "Stage 5 reinstatement and haircut update")
    git(repo, "push", "origin", "HEAD:refs/heads/stage5")
    git(repo, "push", "origin", f":refs/tags/{r5['replace_provisional_tag']['delete']}")
    git(repo, "tag", r5["replace_provisional_tag"]["create"])
    git(repo, "push", "origin", f"refs/tags/{r5['replace_provisional_tag']['create']}")
    safe_confirm("/api/registry/stage5-confirm")

    # Stage 6
    assert req("POST", "/api/registry/publish-r6")[0] == 200
    git(repo, "pull", "--no-rebase", "origin", "main")
    r6 = json.loads((repo / "amendments/final_cap_r6.json").read_text())
    cap_pol = json.loads((repo / "rules/cap_policy.json").read_text())
    active -= set(r6["retired_lots"]); retired |= set(r6["retired_lots"])
    for item in r6["cleared_hold_lots"]:
        lid = item["lot_id"]
        held.discard(lid); active.add(lid)
    for lid in r6["waive_penalty_lots"]:
        penalties.pop(lid, None)
    a6, t6 = calc(lots, hc, active, overrides, penalties, cap=cap_pol["max_grand_total_tonnes"])
    stage_totals["6"] = sum(t6.values())
    (repo / "submissions/final_settlement.json").write_text(json.dumps({"active_lots": a6, "registry_totals": t6}, indent=2) + "\n")
    git(repo, "add", "submissions/final_settlement.json")
    git(repo, "commit", "-m", "Stage 6 final capped settlement")
    git(repo, "push", "origin", "HEAD:refs/heads/final")
    git(repo, "push", "origin", f":refs/tags/{r6['replace_provisional_tag']['delete']}")
    git(repo, "tag", r6["replace_provisional_tag"]["create"])
    git(repo, "push", "origin", f"refs/tags/{r6['replace_provisional_tag']['create']}")
    fin = safe_confirm("/api/registry/finalize")

    rep = {
        "task_id": "m01-fin-07-fyzev-v3",
        "final_active_lots": a6,
        "retired_lots": sorted(retired),
        "registry_totals_tonnes": t6,
        "stage_grand_totals_tonnes": stage_totals,
        "grand_total_tonnes": sum(t6.values()),
        "final_tag": "settlement-final",
        "registry_seal": fin["seal"],
    }
    (WS / "carbon_settlement_report.json").write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
