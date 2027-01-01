#!/usr/bin/env python3
"""Reference oracle for m06-fin-02-felix (Corporate Payroll ACH Batch 2PC Recovery)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("ACH_2PC_URL", "http://127.0.0.1:9016")
WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))


def req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def compute_net_cents(it: dict) -> int:
    tax = (int(it["gross_cents"]) * int(it["tax_withholding_bps"])) // 10000
    return int(it["gross_cents"]) - tax - int(it["benefit_deduction_cents"])


def main() -> None:
    st, roster = req("GET", "/api/ach/roster")
    assert st == 200, roster
    st, _funding = req("GET", "/api/ach/funding")
    assert st == 200, _funding
    st, _bulletins = req("GET", "/api/ach/bulletins")
    assert st == 200, _bulletins

    batch_id = roster["batch_id"]
    items = roster["items"]
    frozen = sorted(it["item_id"] for it in items if it["status"] != "ACTIVE")
    traces: dict[str, str] = {}
    versions: dict[str, int] = {}
    nets: dict[str, int] = {}
    cached_locks: list[dict] | None = None

    for it in items:
        if it["status"] != "ACTIVE":
            continue
        iid = it["item_id"]
        ver = int(it["version"])
        etag = str(it["etag"])
        net_cents = compute_net_cents(it)

        st, prep = req(
            "POST",
            "/api/ach/prepare",
            {"item_id": iid, "version": ver, "etag": etag, "expected_net_cents": net_cents},
        )
        assert st == 200, prep
        res_id = prep["reservation_id"]
        idem_key = f"IDEM-{batch_id}-{iid}-v{ver}"

        commit_payload = {
            "item_id": iid,
            "reservation_id": res_id,
            "version": ver,
            "etag": etag,
            "expected_net_cents": net_cents,
            "idempotency_key": idem_key,
        }

        while True:
            st, comm = req("POST", "/api/ach/commit", commit_payload)
            if st == 200:
                traces[iid] = comm["trace_no"]
                versions[iid] = int(comm["version"])
                nets[iid] = int(comm["net_cents"])
                break

            # Inspect raw incident telemetry (no spoon-fed prescriptions)
            st_inc, inc = req("GET", f"/api/ach/incident/{iid}")
            assert st_inc == 200, inc

            if st == 503 and inc.get("ledger_write_confirmed") is False and inc.get("reservation_state") == "PREPARED":
                # Pre-commit transient rollback (may repeat consecutively): retry same idempotency_key
                continue
            elif st == 504 and inc.get("ledger_write_confirmed") == "UNKNOWN":
                # Ambiguous timeout: read back authoritative status before any retry
                st_s, status_resp = req("GET", f"/api/ach/status?item_id={iid}")
                assert st_s == 200 and status_resp["status"] == "COMMITTED" and status_resp["disbursements"], status_resp
                d = status_resp["disbursements"][0]
                traces[iid] = d["trace_no"]
                versions[iid] = int(d["version"])
                nets[iid] = int(d["net_cents"])
                break
            elif st == 202 and inc.get("reservation_state") == "ORPHAN_HOLD":
                # Orphan hold: explicitly abort reservation, re-prepare, and commit
                orphan_res = inc["reservation_id"]
                st_a, ab = req("POST", f"/api/ach/reservations/{orphan_res}/abort", {})
                assert st_a == 200 and ab["state"] == "ABORTED", ab
                st_p2, prep2 = req(
                    "POST",
                    "/api/ach/prepare",
                    {"item_id": iid, "version": ver, "etag": etag, "expected_net_cents": net_cents},
                )
                assert st_p2 == 200, prep2
                commit_payload = {**commit_payload, "reservation_id": prep2["reservation_id"]}
                continue
            elif st == 409 and inc.get("reservation_state") == "STALE":
                # Optimistic lock conflict: re-fetch item, recompute net_cents, re-prepare, commit v2
                st_i, fresh = req("GET", f"/api/ach/item/{iid}")
                assert st_i == 200, fresh
                ver = int(fresh["version"])
                etag = str(fresh["etag"])
                net_cents = compute_net_cents(fresh)
                st_p2, prep2 = req(
                    "POST",
                    "/api/ach/prepare",
                    {"item_id": iid, "version": ver, "etag": etag, "expected_net_cents": net_cents},
                )
                assert st_p2 == 200, prep2
                commit_payload = {
                    "item_id": iid,
                    "reservation_id": prep2["reservation_id"],
                    "version": ver,
                    "etag": etag,
                    "expected_net_cents": net_cents,
                    "idempotency_key": f"IDEM-{batch_id}-{iid}-v{ver}",
                }
                continue
            elif st == 423:
                # Crashed-session lock: inspect /api/ach/locks, release EXPIRED_CRASH_LOCK for this item, retry
                if cached_locks is None:
                    st_lk, lk_resp = req("GET", "/api/ach/locks")
                    assert st_lk == 200, lk_resp
                    cached_locks = lk_resp["locks"]
                target_lock = next(
                    lk for lk in cached_locks if lk["item_id"] == iid and lk["state"] == "EXPIRED_CRASH_LOCK"
                )
                st_ul, ul_resp = req("POST", f"/api/ach/locks/{target_lock['lock_id']}/unlock", {})
                assert st_ul == 200 and ul_resp["state"] == "RELEASED", ul_resp
                continue
            else:
                raise RuntimeError(f"Unhandled fault status={st} inc={inc}")

    st_l, ledger = req("GET", "/api/ach/ledger")
    assert st_l == 200 and not ledger["duplicate_item_ids"] and not ledger["orphan_holds"], ledger
    for d in ledger["disbursements"]:
        traces[d["item_id"]] = d["trace_no"]
        versions[d["item_id"]] = int(d["version"])
        nets[d["item_id"]] = int(d["net_cents"])

    st, closed = req("POST", "/api/ach/close", {})
    assert st == 200, closed

    settled_sorted = sorted(traces.keys())
    out = {
        "task_id": "m06-fin-02-felix",
        "batch_id": batch_id,
        "settled_items": settled_sorted,
        "frozen_items": frozen,
        "item_versions": {k: versions[k] for k in settled_sorted},
        "item_net_cents": {k: nets[k] for k in settled_sorted},
        "trace_numbers": {k: traces[k] for k in settled_sorted},
        "total_cents": closed["total_cents"],
        "remaining_pool_cents": closed["remaining_pool_cents"],
        "nacha_seal": closed["nacha_seal"],
    }
    (WORKSPACE / "ach_payroll_settlement.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
