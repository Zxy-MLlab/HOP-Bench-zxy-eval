#!/usr/bin/env python3
"""Reference oracle for m04-sec-06-kindness-7."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    return json.loads(subprocess.check_output(["iam-stream", *args], text=True))


def main() -> None:
    pol = run_cli("describe-policy")
    mfa_wt = int(pol["mfa_exemption_weight"])
    ous = {o["ou_id"]: dict(o) for o in run_cli("list-ous")["ous"]}
    archived: set[str] = set()

    for cid in ("C1", "C2", "C3", "C4"):
        mandate_id = ""
        for rec in run_cli("fetch-cycle", cid)["records"]:
            if rec.get("tag") != "IAM_HYGIENE_MANDATE":
                continue
            mandate_id = rec["mandate_id"]
            oid, act = rec["ou_id"], rec["action"]
            if act == "ROTATE_KEYS":
                ous[oid]["stale_keys"] += int(rec["delta_keys"])
            elif act == "GRANT_EXEMPTION":
                ous[oid]["mfa_exempt"] += int(rec["delta_mfa_exempt"])
            elif act == "PRIVILEGE_CREEP":
                ous[oid]["priv_factor"] += int(rec["delta_priv"])
            elif act == "OU_ARCHIVED":
                archived.add(oid)
        run_cli("ack-cycle", cid, "--mandate-id", mandate_id)

    active = sorted(oid for oid in ous if oid not in archived)
    debt = {
        oid: ous[oid]["stale_keys"] * ous[oid]["priv_factor"] + ous[oid]["mfa_exempt"] * mfa_wt
        for oid in active
    }
    total = sum(debt.values())
    sealed = run_cli("seal-hygiene", "--total", str(total), "--active", ",".join(active))
    out = {
        "task_id": "m04-sec-06-kindness-7",
        "active_ous": active,
        "archived_ous": sorted(archived),
        "debt_by_ou": debt,
        "total_hygiene_debt": total,
        "archive_seal": sealed["archive_seal"],
    }
    Path("/workspace/iam_hygiene_archive.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
