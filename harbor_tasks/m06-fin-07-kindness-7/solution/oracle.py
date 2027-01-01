#!/usr/bin/env python3
"""Independent CLI-based oracle for m06-fin-07-kindness-7 (supports proactive and reactive lock clearing)."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cli(cli_cmd: list[str], base_url: str, *args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [*cli_cmd, "--base-url", base_url, *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    lines = proc.stderr.strip().splitlines()
    status = 0
    if lines and lines[0].startswith("HTTP "):
        try:
            status = int(lines[0].split()[1])
        except Exception:
            status = 0
        payload_raw = "\n".join(lines[1:]).strip()
    else:
        payload_raw = proc.stderr.strip()
    try:
        payload = json.loads(payload_raw) if payload_raw else {}
    except Exception:
        payload = {"raw_error": payload_raw}
    return status, payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8825")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-path", default="")
    ap.add_argument(
        "--lock-strategy",
        choices=("proactive", "reactive"),
        default="proactive",
        help="proactive: inspect/release expired locks before settling; reactive: clear after 423.",
    )
    args = ap.parse_args()

    if args.cli_path:
        cli_cmd = [sys.executable, "-I", args.cli_path]
    elif shutil.which("clrcorr-cli"):
        cli_cmd = ["clrcorr-cli"]
    else:
        cli_cmd = [sys.executable, "-I", "/usr/local/bin/clrcorr-cli"]

    b = args.base_url.rstrip("/")
    manifest = json.loads((args.workspace / "public" / "manifest.json").read_text(encoding="utf-8"))

    # 1. Live fee bulletins
    st, bul = run_cli(cli_cmd, b, "bulletins")
    assert st == 200, (st, bul)
    overrides: dict[str, int] = bul["fee_overrides_pct"]

    # 2. Git audit log & revert any corrupted draft before settling
    st, glog = run_cli(cli_cmd, b, "git-log")
    assert st == 200, (st, glog)
    reverted_drafts: list[str] = []
    for c in glog.get("commits", []):
        if c.get("commit_type") == "corrupted_draft":
            rst, rbody = run_cli(cli_cmd, b, "rollback-draft", c["sha"])
            assert rst == 200, (rst, rbody)
            reverted_drafts.append(rbody["reverted_sha"])

    released_locks: list[str] = []
    healed_nodes: list[str] = []

    def clear_expired_locks() -> None:
        lst, lbody = run_cli(cli_cmd, b, "locks")
        assert lst == 200, (lst, lbody)
        for lk in lbody.get("locks", []):
            if lk.get("expired") and not lk.get("released"):
                rel_st, rel_body = run_cli(cli_cmd, b, "release-lock", lk["lock_id"])
                assert rel_st == 200, (rel_st, rel_body)
                if lk["lock_id"] not in released_locks:
                    released_locks.append(lk["lock_id"])

    # 3. Proactive lock hygiene (if selected)
    if args.lock_strategy == "proactive":
        clear_expired_locks()

    # 4. Process items: hold frozen, settle non-frozen with incident-driven recovery
    held_items: list[str] = []
    settled_items: dict[str, dict[str, int]] = {}

    for it in manifest["items"]:
        iid = it["item_id"]
        if it["frozen"]:
            hst, hbody = run_cli(cli_cmd, b, "hold", iid)
            assert hst == 200, (hst, hbody)
            held_items.append(iid)
            continue

        pct = int(overrides.get(iid, it["fee_pct"]))
        rev = 1
        while True:
            sst, sbody = run_cli(
                cli_cmd, b, "settle", iid, "--fee-pct", str(pct), "--rev", str(rev)
            )
            if sst == 200:
                fee = (int(it["gross"]) * pct) // 100
                settled_items[iid] = {
                    "gross": int(it["gross"]),
                    "fee_pct": pct,
                    "fee": fee,
                    "net": int(it["gross"]) - fee,
                }
                break
            elif sst == 423:
                clear_expired_locks()
                continue
            elif sst == 502:
                inc_ref = sbody.get("incident_ref")
                assert inc_ref, sbody
                ist, ibody = run_cli(cli_cmd, b, "incident", inc_ref)
                assert ist == 200, (ist, ibody)
                if ibody.get("node_state") == "CRASHED":
                    nid = ibody["node_id"]
                    nh_st, nh_body = run_cli(cli_cmd, b, "node-heal", nid)
                    assert nh_st == 200, (nh_st, nh_body)
                    if nid not in healed_nodes:
                        healed_nodes.append(nid)
                continue
            elif sst == 503:
                inc_ref = sbody.get("incident_ref")
                assert inc_ref, sbody
                ist, ibody = run_cli(cli_cmd, b, "incident", inc_ref)
                assert ist == 200, (ist, ibody)
                if ibody.get("node_state") == "CRASHED":
                    nid = ibody["node_id"]
                    nh_st, nh_body = run_cli(cli_cmd, b, "node-heal", nid)
                    assert nh_st == 200, (nh_st, nh_body)
                    if nid not in healed_nodes:
                        healed_nodes.append(nid)
                continue
            elif sst == 504:
                inc_ref = sbody.get("incident_ref")
                assert inc_ref, sbody
                ist, ibody = run_cli(cli_cmd, b, "incident", inc_ref)
                assert ist == 200, (ist, ibody)
                if ibody.get("commit_persisted"):
                    fee = (int(it["gross"]) * pct) // 100
                    settled_items[iid] = {
                        "gross": int(it["gross"]),
                        "fee_pct": pct,
                        "fee": fee,
                        "net": int(it["gross"]) - fee,
                    }
                    break
                continue
            elif sst == 409:
                qst, qbody = run_cli(cli_cmd, b, "item", iid)
                assert qst == 200, (qst, qbody)
                pct = int(qbody["fee_pct"])
                rev = int(qbody["rev"])
                continue
            else:
                raise RuntimeError(f"Unexpected settle error {sst}: {sbody}")

    # 5. Reconcile then seal
    rec_st, rec_body = run_cli(cli_cmd, b, "reconcile")
    assert rec_st == 200, (rec_st, rec_body)

    seal_st, seal_body = run_cli(cli_cmd, b, "seal")
    assert seal_st == 200, (seal_st, seal_body)

    report = {
        "batch_id": manifest["batch_id"],
        "settled_count": len(settled_items),
        "held_count": len(held_items),
        "held_items": sorted(held_items),
        "reverted_drafts": sorted(reverted_drafts),
        "released_locks": sorted(released_locks),
        "healed_nodes": sorted(healed_nodes),
        "total_gross": sum(v["gross"] for v in settled_items.values()),
        "total_fee": sum(v["fee"] for v in settled_items.values()),
        "total_net": sum(v["net"] for v in settled_items.values()),
        "settled_items": dict(sorted(settled_items.items())),
        "reconcile_digest": rec_body["reconcile_digest"],
        "git_seal_tag": seal_body["git_seal_tag"],
        "seal": seal_body["seal"],
    }
    (args.workspace / "clearing_correction_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
