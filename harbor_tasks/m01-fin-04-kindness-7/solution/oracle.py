#!/usr/bin/env python3
"""Reference oracle for m01-fin-04-kindness-7."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def http_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def compute_quotas(banks: list[dict], ceiling_m: int) -> dict[str, int]:
    ordered = sorted(banks, key=lambda b: (int(b["priority_tier"]), b["bank_id"]))
    rem = ceiling_m
    out: dict[str, int] = {}
    for b in ordered:
        eff = min(int(b["requested_quota_m"]), int(b["hard_cap_m"]))
        alloc = min(rem, eff)
        out[b["bank_id"]] = alloc
        rem -= alloc
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9003")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    http_json(args.base_url, "GET", "/api/corridor/config")

    while True:
        snap = http_json(args.base_url, "GET", "/api/corridor/banks")
        wave = int(snap["wave"])
        ceiling = int(snap["wave_ceiling_m"])
        if wave >= 2:
            http_json(args.base_url, "GET", "/api/corridor/recalls")
        quotas = compute_quotas(snap["banks"], ceiling)
        http_json(args.base_url, "POST", "/api/corridor/quotas", {"wave": wave, "quotas_m": quotas})
        adv = http_json(args.base_url, "POST", "/api/corridor/waves/advance", {})
        if adv.get("converged") is True:
            break

    sealed = http_json(args.base_url, "POST", "/api/corridor/seal", {})
    deliverable = {
        "corridor_id": sealed["corridor_id"],
        "waves_settled": sealed["waves_settled"],
        "final_ceiling_m": sealed["final_ceiling_m"],
        "residual_cap_m": sealed["residual_cap_m"],
        "recalled_banks": sealed["recalled_banks"],
        "promoted_banks": sealed["promoted_banks"],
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
