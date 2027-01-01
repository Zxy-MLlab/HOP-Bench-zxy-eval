#!/usr/bin/env python3
"""Reference oracle solution for m06-fin-03-felix-robot using official dtcc-cli."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPORT_PATH = Path(os.environ.get("WORKSPACE", "/workspace")) / "coupon_settlement_report.json"


def _cli_cmd() -> list[str]:
    if shutil.which("dtcc-cli"):
        return ["dtcc-cli"]
    local_cli = Path(__file__).resolve().parent.parent / "environment" / "cli" / "dtcc_cli.py"
    if local_cli.is_file():
        return [sys.executable, "-B", str(local_cli)]
    return [sys.executable, "-B", "/opt/dtcc_cli/dtcc_cli.py"]


def run_cli(*args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [*_cli_cmd(), *args],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    body: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            body = json.loads(proc.stdout)
        except json.JSONDecodeError:
            body = {"raw": proc.stdout}
    return proc.returncode, body


def fetch_page_with_retry(page: int) -> list[dict[str, Any]]:
    for _ in range(5):
        rc, body = run_cli("entitlements", "--page", str(page))
        if rc == 0:
            return body["items"]
        if rc == 53:
            time.sleep(0.15)
            continue
        raise RuntimeError(f"Page {page} failed: rc={rc} body={body}")
    raise RuntimeError(f"Page {page} exhausted retries")


def run_oracle(proactive_lock_release: bool = True) -> None:
    rc, batch = run_cli("batch")
    assert rc == 0, batch
    batch_id = batch["batch_id"]

    released_expired: list[str] = []
    preserved_active: list[str] = []

    if proactive_lock_release:
        rc, locks_resp = run_cli("locks")
        assert rc == 0, locks_resp
        for lk in locks_resp.get("locks", []):
            if lk.get("lease_expired") and lk.get("status") == "HELD":
                rc_r, _ = run_cli("release-lock", lk["lock_id"])
                assert rc_r == 0
                released_expired.append(lk["lock_id"])
            elif not lk.get("lease_expired"):
                preserved_active.append(lk["lock_id"])

    entitlements: list[dict[str, Any]] = []
    for p in range(1, int(batch["total_pages"]) + 1):
        entitlements.extend(fetch_page_with_retry(p))

    frozen_isins: set[str] = set()
    for isin in sorted({c["isin"] for c in entitlements}):
        rc_i, info = run_cli("isin-status", isin)
        assert rc_i == 0, info
        if info["status"] == "FROZEN":
            frozen_isins.add(isin)

    held_coupons: list[str] = []
    eligible_by_tranche: dict[str, list[dict[str, Any]]] = {}
    coupon_meta: dict[str, dict[str, Any]] = {}

    for c in entitlements:
        cid = c["coupon_id"]
        coupon_meta[cid] = c
        if c["isin"] in frozen_isins:
            rc_h, _ = run_cli("hold", cid, "--reason", "frozen_isin")
            assert rc_h == 0
            held_coupons.append(cid)
            continue

        rc_t, treaty = run_cli("tax-treaty", cid)
        assert rc_t == 0, treaty
        if int(treaty.get("replica_lag_sec", 0)) > 0:
            rc_tp, treaty = run_cli("tax-treaty", cid, "--primary")
            assert rc_tp == 0, treaty

        gross = float(c["gross_usd"])
        rate = float(treaty["wht_rate"])
        wht_usd = round(gross * rate, 2)
        net_usd = round(gross - wht_usd, 2)
        eligible_by_tranche.setdefault(c["tranche_id"], []).append(
            {
                "coupon_id": cid,
                "version_token": treaty["version_token"],
                "wht_rate": rate,
                "wht_usd": wht_usd,
                "net_usd": net_usd,
            }
        )

    settled_coupons: dict[str, dict[str, Any]] = {}

    for tranche_id in sorted(eligible_by_tranche.keys()):
        pending_items = list(eligible_by_tranche[tranche_id])
        attempt = 0
        while pending_items:
            attempt += 1
            payload = {
                "batch_id": batch_id,
                "checkpoint_id": f"cp-{tranche_id.lower()}-{attempt}",
                "items": pending_items,
            }
            rc_s, resp = run_cli("batch-submit", "--json", json.dumps(payload))
            for ci in resp.get("committed_items", []):
                cid = ci["coupon_id"]
                meta = coupon_meta[cid]
                settled_coupons[cid] = {
                    "isin": meta["isin"],
                    "gross_usd": float(meta["gross_usd"]),
                    "wht_rate": float(ci["wht_rate"]),
                    "wht_usd": float(ci["wht_usd"]),
                    "net_usd": float(ci["net_usd"]),
                    "version_token": ci["version_token"],
                    "payout_count": int(ci["payout_count"]),
                }

            if rc_s == 0:
                pending_items = []
                break

            # Inspect incident telemetry on non-200
            inc_id = resp.get("incident_id")
            if inc_id:
                run_cli("incident", inc_id)

            next_items: list[dict[str, Any]] = []
            by_cid = {it["coupon_id"]: it for it in pending_items}
            need_lock_release = False

            for fi in resp.get("failed_items", []):
                cid = fi["coupon_id"]
                st_code = int(fi["item_status"])
                if st_code == 423:
                    need_lock_release = True
                    next_items.append(by_cid[cid])
                elif st_code == 409:
                    rc_tp, treaty = run_cli("tax-treaty", cid, "--primary")
                    assert rc_tp == 0, treaty
                    gross = float(coupon_meta[cid]["gross_usd"])
                    rate = float(treaty["wht_rate"])
                    wht_usd = round(gross * rate, 2)
                    net_usd = round(gross - wht_usd, 2)
                    next_items.append(
                        {
                            "coupon_id": cid,
                            "version_token": treaty["version_token"],
                            "wht_rate": rate,
                            "wht_usd": wht_usd,
                            "net_usd": net_usd,
                        }
                    )
                elif st_code == 503:
                    next_items.append(by_cid[cid])
                else:
                    raise RuntimeError(f"Unexpected item failure: {fi}")

            if need_lock_release:
                rc_l, locks_resp = run_cli("locks")
                assert rc_l == 0, locks_resp
                for lk in locks_resp.get("locks", []):
                    if lk.get("lease_expired") and lk.get("status") == "HELD":
                        rc_r, _ = run_cli("release-lock", lk["lock_id"])
                        assert rc_r == 0
                        if lk["lock_id"] not in released_expired:
                            released_expired.append(lk["lock_id"])
                    elif not lk.get("lease_expired") and lk["lock_id"] not in preserved_active:
                        preserved_active.append(lk["lock_id"])

            pending_items = next_items

    if not preserved_active:
        rc_l, locks_resp = run_cli("locks")
        assert rc_l == 0
        for lk in locks_resp.get("locks", []):
            if not lk.get("lease_expired"):
                preserved_active.append(lk["lock_id"])

    rc_f, _ = run_cli("finalize")
    assert rc_f == 0

    report = {
        "batch_id": batch_id,
        "settled_count": len(settled_coupons),
        "held_count": len(held_coupons),
        "total_gross_settled_usd": round(sum(v["gross_usd"] for v in settled_coupons.values()), 2),
        "total_wht_usd": round(sum(v["wht_usd"] for v in settled_coupons.values()), 2),
        "total_net_disbursed_usd": round(sum(v["net_usd"] for v in settled_coupons.values()), 2),
        "held_coupons": sorted(held_coupons),
        "released_expired_locks": sorted(released_expired),
        "preserved_active_locks": sorted(preserved_active),
        "settled_coupons": dict(sorted(settled_coupons.items())),
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle(proactive_lock_release=True)
