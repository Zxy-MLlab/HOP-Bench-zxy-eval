#!/usr/bin/env python3
"""Reference oracle solution for m06-fin-03-felix-robot."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = os.environ.get("CLEARING_URL", "http://127.0.0.1:8787").rstrip("/")
REPORT_PATH = Path(os.environ.get("WORKSPACE", "/workspace")) / "coupon_settlement_report.json"


def http_json(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], dict[str, str]]:
    url = f"{BASE_URL}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return exc.code, body, {k.lower(): v for k, v in exc.headers.items()}


def fetch_page_with_retry(page: int) -> list[dict[str, Any]]:
    for _ in range(5):
        st, body, hdrs = http_json("GET", f"/api/entitlements?page={page}")
        if st == 200:
            return body["items"]
        if st == 429:
            time.sleep(min(float(hdrs.get("retry-after", "0.5")), 1.0))
            continue
        if st == 503:
            time.sleep(0.2)
            continue
        raise RuntimeError(f"Page {page} failed: {st} {body}")
    raise RuntimeError(f"Page {page} exhausted retries")


def run_oracle(reverse_order: bool = False) -> None:
    st, batch, _ = http_json("GET", "/api/batch")
    assert st == 200
    batch_id = batch["batch_id"]

    # Check reservations & abort any orphaned prior-shift locks
    st, res_list, _ = http_json("GET", "/api/reservations?status=PREPARED_ORPHANED")
    assert st == 200
    aborted_orphans: list[str] = []
    for r in res_list.get("reservations", []):
        st_a, _, _ = http_json("POST", "/api/settlement/abort", {"reservation_id": r["reservation_id"]})
        assert st_a == 200
        aborted_orphans.append(r["reservation_id"])

    entitlements: list[dict[str, Any]] = []
    for p in range(1, int(batch["total_pages"]) + 1):
        entitlements.extend(fetch_page_with_retry(p))

    # Process non-CPN-17 first or reverse order (keep CPN-17 after >=5 commits so mid-batch event fires naturally)
    if reverse_order:
        entitlements = [c for c in reversed(entitlements) if c["coupon_id"] != "CPN-17"] + [
            c for c in entitlements if c["coupon_id"] == "CPN-17"
        ]

    frozen_isins: set[str] = set()
    for isin in sorted({c["isin"] for c in entitlements}):
        st_i, info, _ = http_json("GET", f"/api/isin/{isin}/status")
        assert st_i == 200
        if info["status"] == "FROZEN":
            frozen_isins.add(isin)

    held_coupons: list[str] = []
    settled_coupons: dict[str, dict[str, Any]] = {}

    for c in entitlements:
        cid = c["coupon_id"]
        isin = c["isin"]
        gross = float(c["gross_usd"])

        if isin in frozen_isins:
            st_h, _, _ = http_json("POST", "/api/settlement/hold", {"coupon_id": cid, "reason": "frozen_isin"})
            assert st_h == 200
            held_coupons.append(cid)
            continue

        # Always fetch live tax treaty; if replica lag > 0, refresh from primary!
        st_t, treaty, hdrs_t = http_json("GET", f"/api/tax-treaty/{cid}")
        assert st_t == 200
        lag = int(hdrs_t.get("x-replica-lag-sec", "0") or "0")
        if lag > 0:
            st_tp, treaty, _ = http_json("GET", f"/api/tax-treaty/{cid}?consistency=primary")
            assert st_tp == 200

        version_token = treaty["version_token"]
        wht_rate = float(treaty["wht_rate"])

        st_p, prep, _ = http_json(
            "POST",
            "/api/settlement/prepare",
            {
                "coupon_id": cid,
                "idempotency_key": f"{batch_id}-{cid}-v1",
                "version_token": version_token,
                "wht_rate": wht_rate,
            },
        )
        if st_p == 503:
            st_p, prep, _ = http_json(
                "POST",
                "/api/settlement/prepare",
                {
                    "coupon_id": cid,
                    "idempotency_key": f"{batch_id}-{cid}-v1",
                    "version_token": version_token,
                    "wht_rate": wht_rate,
                },
            )
        if st_p == 409:
            st_tp, treaty, _ = http_json("GET", f"/api/tax-treaty/{cid}?consistency=primary")
            assert st_tp == 200
            version_token = treaty["version_token"]
            wht_rate = float(treaty["wht_rate"])
            st_p, prep, _ = http_json(
                "POST",
                "/api/settlement/prepare",
                {
                    "coupon_id": cid,
                    "idempotency_key": f"{batch_id}-{cid}-primary",
                    "version_token": version_token,
                    "wht_rate": wht_rate,
                },
            )
        assert st_p == 200, f"Prepare failed for {cid}: {st_p} {prep}"

        st_c, com, _ = http_json("POST", "/api/settlement/commit", {"reservation_id": prep["reservation_id"]})
        if st_c == 502:
            st_q, ledger_row, _ = http_json("GET", f"/api/settlement/status/{cid}")
            assert st_q == 200
            if ledger_row["status"] == "COMMITTED":
                wht_usd, net_usd, payout_count = float(ledger_row["wht_usd"]), float(ledger_row["net_usd"]), int(ledger_row["payout_count"])
            elif ledger_row["status"] == "ROLLED_BACK":
                st_p2, prep2, _ = http_json(
                    "POST",
                    "/api/settlement/prepare",
                    {
                        "coupon_id": cid,
                        "idempotency_key": f"{batch_id}-{cid}-retry",
                        "version_token": version_token,
                        "wht_rate": wht_rate,
                    },
                )
                assert st_p2 == 200
                st_c2, com2, _ = http_json("POST", "/api/settlement/commit", {"reservation_id": prep2["reservation_id"]})
                assert st_c2 == 200
                wht_usd, net_usd, payout_count = float(com2["wht_usd"]), float(com2["net_usd"]), int(com2["payout_count"])
            else:
                raise RuntimeError(f"Unexpected post-502 state for {cid}: {ledger_row}")
        else:
            assert st_c == 200, f"Commit failed for {cid}: {st_c} {com}"
            wht_usd, net_usd, payout_count = float(com["wht_usd"]), float(com["net_usd"]), int(com["payout_count"])

        settled_coupons[cid] = {
            "isin": isin,
            "gross_usd": gross,
            "wht_rate": wht_rate,
            "wht_usd": wht_usd,
            "net_usd": net_usd,
            "version_token": version_token,
            "payout_count": payout_count,
        }

    st_f, _, _ = http_json("POST", "/api/batch/finalize", {})
    assert st_f == 200

    report = {
        "batch_id": batch_id,
        "settled_count": len(settled_coupons),
        "held_count": len(held_coupons),
        "total_gross_settled_usd": round(sum(v["gross_usd"] for v in settled_coupons.values()), 2),
        "total_wht_usd": round(sum(v["wht_usd"] for v in settled_coupons.values()), 2),
        "total_net_disbursed_usd": round(sum(v["net_usd"] for v in settled_coupons.values()), 2),
        "held_coupons": sorted(held_coupons),
        "aborted_orphan_reservations": sorted(aborted_orphans),
        "settled_coupons": dict(sorted(settled_coupons.items())),
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
