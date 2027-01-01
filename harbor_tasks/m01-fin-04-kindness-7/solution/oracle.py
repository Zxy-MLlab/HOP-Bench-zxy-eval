#!/usr/bin/env python3
"""Reference oracle for m01-fin-04-kindness-7."""
from __future__ import annotations

import argparse
import csv
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

SLA_RETRIES = {"TIER_1": 4, "TIER_2": 3, "TIER_3": 2}


def load_collateral_caps(csv_path: Path) -> dict[str, int]:
    caps: dict[str, int] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            bid = row["bank_id"].strip()
            pledged = int(row["pledged_collateral_m"])
            haircut = int(row["haircut_bps"])
            caps[bid] = (pledged * (10000 - haircut)) // 10000
    return caps


def http_json(base_url: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else (b"{}" if method == "POST" else None)
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def http_json_retry_busy(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    for _ in range(5):
        st, obj = http_json(base_url, method, path, payload)
        if st == 503 and obj.get("error") == "transient_busy":
            time.sleep(0.02)
            continue
        if st != 200:
            raise RuntimeError(f"Unexpected HTTP {st} on {method} {path}: {obj}")
        return obj
    raise RuntimeError(f"Exceeded transient_busy retries on {method} {path}")


def compute_quotas(banks: list[dict], collateral_caps: dict[str, int], ceiling_m: int) -> dict[str, int]:
    ordered = sorted(banks, key=lambda b: (int(b["priority_tier"]), b["bank_id"]))
    rem = ceiling_m
    out: dict[str, int] = {}
    for b in ordered:
        bid = b["bank_id"]
        eff = min(int(b["requested_quota_m"]), int(b["hard_cap_m"]), collateral_caps[bid])
        alloc = min(rem, eff)
        out[bid] = alloc
        rem -= alloc
    return out


def drain_stage_dispatches(base_url: str, stage: int) -> None:
    while True:
        st, tl = http_json(base_url, "GET", "/api/corridor/dispatches")
        if st != 200:
            raise RuntimeError(f"GET /dispatches failed: {st} {tl}")
        stage_open = [
            tk for tk in tl["tickets"]
            if int(tk["stage"]) == stage and tk["status"] not in ("SETTLED", "QUARANTINED")
        ]
        if not stage_open:
            break
        spawned_any = False
        for tk in stage_open:
            tid = tk["ticket_id"]
            sla = tk["sla_class"]
            exact_retries = SLA_RETRIES[sla]
            fails = 0
            started = False
            while True:
                cs, resp = http_json(base_url, "POST", f"/api/corridor/dispatches/{tid}/process", {})
                if cs == 200:
                    started = True
                    break
                if cs == 202:
                    time.sleep(0.01)
                    continue
                if cs == 503:
                    fails += 1
                    if fails == exact_retries:
                        qs, qresp = http_json(base_url, "POST", f"/api/corridor/dispatches/{tid}/quarantine", {})
                        if qs != 200:
                            raise RuntimeError(f"quarantine failed for {tid}: {qs} {qresp}")
                        break
                    continue
                raise RuntimeError(f"Unexpected status {cs} processing {tid}: {resp}")
            if not started:
                continue
            while True:
                es, ev = http_json(base_url, "GET", f"/api/corridor/dispatches/{tid}/events")
                if es != 200:
                    raise RuntimeError(f"events failed for {tid}: {es} {ev}")
                if ev.get("status") == "STALLED":
                    rs, rresp = http_json(base_url, "POST", f"/api/corridor/dispatches/{tid}/reroute", {})
                    if rs != 200:
                        raise RuntimeError(f"reroute failed for {tid}: {rs} {rresp}")
                    continue
                if ev.get("final") is True:
                    if ev.get("spawned_ticket"):
                        spawned_any = True
                    break
        if not spawned_any:
            break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9003")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--collateral-csv", type=Path, default=None)
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    csv_path = args.collateral_csv or (args.workspace / "public" / "corridor_collateral_schedule.csv")
    collateral_caps = load_collateral_caps(csv_path)

    cfg = http_json_retry_busy(args.base_url, "GET", "/api/corridor/config")
    dispute_ledger: dict[str, dict] = {}
    withdrawn_done: set[str] = set()
    cur_wave = int(cfg["current_wave"])

    while True:
        if cur_wave >= 2:
            recalls = http_json_retry_busy(args.base_url, "GET", "/api/corridor/recalls")
            for n in recalls["recalls"]:
                atype = n["adjustment_type"]
                if atype == "DISPUTE_HOLD":
                    dispute_ledger[n["dispute_id"]] = {
                        "bank_id": n["bank_id"],
                        "origin_wave": int(n["origin_wave"]),
                        "withheld_m": int(n["withheld_m"]),
                    }
                elif atype == "DISPUTE_WITHDRAWAL" and int(n["unlock_wave"]) == cur_wave:
                    did = n["dispute_id"]
                    if did in withdrawn_done:
                        continue
                    info = dispute_ledger[did]
                    http_json_retry_busy(
                        args.base_url,
                        "POST",
                        "/api/corridor/disputes/withdraw",
                        {
                            "dispute_id": did,
                            "bank_id": info["bank_id"],
                            "origin_wave": info["origin_wave"],
                            "restored_m": info["withheld_m"],
                        },
                    )
                    withdrawn_done.add(did)

        snap = http_json_retry_busy(args.base_url, "GET", "/api/corridor/banks")
        wave = int(snap["wave"])
        ceiling = int(snap["wave_ceiling_m"])
        quotas = compute_quotas(snap["banks"], collateral_caps, ceiling)
        http_json_retry_busy(args.base_url, "POST", "/api/corridor/quotas", {"wave": wave, "quotas_m": quotas})
        drain_stage_dispatches(args.base_url, wave)
        adv = http_json_retry_busy(args.base_url, "POST", "/api/corridor/waves/advance", {})
        if adv.get("converged") is True and int(adv.get("pending_confirmations", 0)) == 0:
            break
        cur_wave = int(adv["wave"])

    sealed = http_json_retry_busy(args.base_url, "POST", "/api/corridor/seal", {})
    deliverable = {
        "corridor_id": sealed["corridor_id"],
        "waves_settled": sealed["waves_settled"],
        "final_ceiling_m": sealed["final_ceiling_m"],
        "residual_cap_m": sealed["residual_cap_m"],
        "recalled_banks": sealed["recalled_banks"],
        "promoted_banks": sealed["promoted_banks"],
        "withdrawn_disputes": sealed["withdrawn_disputes"],
        "wave_ceilings_m": sealed["wave_ceilings_m"],
        "final_quotas_m": sealed["final_quotas_m"],
        "converged": sealed["converged"],
        "sealed": sealed["sealed"],
        "corridor_seal_digest": sealed["corridor_seal_digest"],
    }
    (args.workspace / "corridor_convergence_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
