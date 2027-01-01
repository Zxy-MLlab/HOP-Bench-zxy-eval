#!/usr/bin/env python3
"""Reference oracle for m01-fin-20-fyzev using official carbon-cli over Unix socket."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

CLI_BIN = os.environ.get("CARBON_CLI", "/usr/local/bin/carbon-cli")
WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))


def run_cli(*args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [CLI_BIN, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ.copy(),
    )
    raw = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
    data = json.loads(raw) if raw else {}
    return proc.returncode, data


def compute_portfolio(
    lots: list[dict[str, Any]],
    active_ids: set[str],
    vintage_bp: dict[str, int],
    method_bp: dict[str, int],
    floor_bp: dict[str, int],
    overrides: dict[str, int],
    penalties: dict[str, int],
    cap_limit: int | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    act: dict[str, int] = {}
    reg_map = {l["lot_id"]: l["registry"] for l in lots}
    for l in lots:
        lid = l["lot_id"]
        if lid not in active_ids:
            continue
        if lid in overrides:
            bp = overrides[lid]
        else:
            bp = vintage_bp[str(l["vintage"])] + method_bp[l["methodology"]] + penalties.get(lid, 0)
            if l["registry"] in floor_bp:
                bp = max(bp, floor_bp[l["registry"]])
        act[lid] = (l["gross_tonnes"] * (10000 - bp)) // 10000
    if cap_limit is not None:
        excess = sum(act.values()) - cap_limit
        if excess > 0:
            for lid, val in sorted(act.items(), key=lambda kv: (kv[1], kv[0])):
                cut = min(val, excess)
                act[lid] -= cut
                excess -= cut
                if excess == 0:
                    break
    totals = {"EU-ETS": 0, "GOLD-STD": 0, "VCS-INTL": 0}
    for lid, val in act.items():
        totals[reg_map[lid]] += val
    return dict(sorted(act.items())), totals


def load_ledger(path: Path) -> dict[str, Any]:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "charter_read": False,
        "lots": [],
        "active": [],
        "retired": [],
        "held": [],
        "vintage_bp": {},
        "method_bp": {},
        "floor_bp": {},
        "overrides": {},
        "penalties": {},
        "wave_history": {},
        "retro_net_delta": 0,
    }


def save_ledger(path: Path, state: dict[str, Any]) -> None:
    path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    ledger_path = Path(os.environ.get("ORACLE_LEDGER", str(WORKSPACE / ".oracle_state.json")))
    st = load_ledger(ledger_path)

    if not st["charter_read"]:
        rc, _ = run_cli("charter")
        assert rc == 0, f"charter failed: {rc}"
        st["charter_read"] = True

    while True:
        rc, status_doc = run_cli("status")
        assert rc == 0, (rc, status_doc)
        if status_doc.get("finalized"):
            break

        cur_wave = int(status_doc["current_wave"])
        rc, wdata = run_cli("wave-data", "--wave", str(cur_wave))
        assert rc == 0, (cur_wave, rc, wdata)
        d = wdata["directives"]

        if cur_wave == 1:
            st["lots"] = wdata["vintage_lots"]
            st["active"] = sorted(l["lot_id"] for l in st["lots"] if l["initial_status"] == "ACTIVE")
            st["retired"] = sorted(l["lot_id"] for l in st["lots"] if l["initial_status"] == "RETIRED")
            st["held"] = []
            st["vintage_bp"] = dict(d["vintage_haircut_bp"])
            st["method_bp"] = dict(d["methodology_surcharge_bp"])
            st["floor_bp"] = dict(d.get("floor_haircut_bp") or {})

        active = set(st["active"])
        retired = set(st["retired"])
        held = set(st["held"])
        vh = dict(st["vintage_bp"])
        ms = dict(st["method_bp"])
        floors = dict(st["floor_bp"])
        overrides = dict(st["overrides"])
        penalties = dict(st["penalties"])

        # Apply mid-flight rule patches
        for k, v in (d.get("vintage_haircut_bp_patch") or {}).items():
            vh[str(k)] = int(v)
        for k, v in (d.get("methodology_surcharge_bp_patch") or {}).items():
            ms[str(k)] = int(v)
        for k, v in (d.get("floor_haircut_bp_patch") or {}).items():
            floors[str(k)] = int(v)

        for lid in d.get("reopen_lots") or []:
            retired.discard(lid)
            active.add(lid)
        for lid in d.get("retire_lots") or []:
            active.discard(lid)
            held.discard(lid)
            retired.add(lid)
        for lid in d.get("clear_hold_lots") or []:
            held.discard(lid)
            active.add(lid)
        for lid, bp in (d.get("override_haircut_bp") or {}).items():
            overrides[lid] = int(bp)
        for lid in d.get("lift_override_lots") or []:
            overrides.pop(lid, None)
        for item in d.get("reinstate_lots") or []:
            lid = item["lot_id"]
            retired.discard(lid)
            active.add(lid)
            penalties[lid] = int(item["penalty_bp"])
        for lid in d.get("waive_penalty_lots") or []:
            penalties.pop(lid, None)

        # SLA-tiered attestations
        for req in d.get("attest_requests") or []:
            lid = req["lot_id"]
            tier = req["tier"]
            max_503 = 2 if tier == "EXPEDITED" else 3
            fails = 0
            while True:
                arc, adoc = run_cli("attest", "--lot", lid)
                if arc == 0:
                    break
                if adoc.get("status") == 202:
                    continue
                if adoc.get("status") == 503:
                    fails += 1
                    if fails >= max_503:
                        active.discard(lid)
                        held.add(lid)
                        break
                else:
                    raise RuntimeError(f"Unexpected attest response: {arc} {adoc}")

        # Retroactive cross-wave adjustments (computed from local cross-turn ledger!)
        for rule in d.get("retroactive_rules") or []:
            tw = str(rule["target_wave"])
            hist = st["wave_history"][tw]
            orig_lots = hist["active_lots"]
            r_vh = dict(hist["vintage_bp"])
            r_ms = dict(hist["method_bp"])
            r_floors = dict(hist["floor_bp"])
            r_ov = dict(hist["overrides"])
            r_pen = dict(hist["penalties"])
            ov_patch = rule.get("retroactive_override") or {}
            for k, v in (ov_patch.get("vintage_haircut_bp") or {}).items():
                r_vh[str(k)] = int(v)
            for k, v in (ov_patch.get("methodology_surcharge_bp") or {}).items():
                r_ms[str(k)] = int(v)
            for k, v in (ov_patch.get("override_haircut_bp") or {}).items():
                r_ov[str(k)] = int(v)
            recomp, _ = compute_portfolio(
                st["lots"], set(orig_lots.keys()), r_vh, r_ms, r_floors, r_ov, r_pen
            )
            scope_meth = rule.get("scope_methodology")
            scope_lots = set(rule.get("scope_lots") or [])
            for lot in st["lots"]:
                lid = lot["lot_id"]
                if lid not in orig_lots:
                    continue
                if scope_meth and lot["methodology"] != scope_meth:
                    continue
                if scope_lots and lid not in scope_lots:
                    continue
                delta = recomp[lid] - orig_lots[lid]
                if delta != 0:
                    jrc, jdoc = run_cli(
                        "adjust",
                        "--target-wave", tw,
                        "--receipt", hist["receipt_id"],
                        "--lot", lid,
                        "--delta", str(delta),
                        "--reason", rule["reason_code"],
                    )
                    assert jrc == 0, (jrc, jdoc)
                    st["retro_net_delta"] += delta

        cap_cfg = d.get("portfolio_cap")
        cap_lim = int(cap_cfg["max_grand_total_tonnes"]) if isinstance(cap_cfg, dict) else None
        act_map, reg_tot = compute_portfolio(st["lots"], active, vh, ms, floors, overrides, penalties, cap_limit=cap_lim)

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump({"active_lots": act_map, "registry_totals": reg_tot}, tf, indent=2, sort_keys=True)
            sub_file = Path(tf.name)
        try:
            src, sdoc = run_cli("submit-wave", "--wave", str(cur_wave), "--file", str(sub_file))
            assert src == 0, (src, sdoc)
        finally:
            sub_file.unlink(missing_ok=True)

        st["active"] = sorted(active)
        st["retired"] = sorted(retired)
        st["held"] = sorted(held)
        st["vintage_bp"] = vh
        st["method_bp"] = ms
        st["floor_bp"] = floors
        st["overrides"] = overrides
        st["penalties"] = penalties
        st["wave_history"][str(cur_wave)] = {
            "receipt_id": sdoc["receipt_id"],
            "active_lots": act_map,
            "registry_totals": reg_tot,
            "grand_total": sum(reg_tot.values()),
            "vintage_bp": vh,
            "method_bp": ms,
            "floor_bp": floors,
            "overrides": overrides,
            "penalties": penalties,
        }
        save_ledger(ledger_path, st)

        adv_rc, adv_doc = run_cli("advance")
        if adv_rc == 25 and adv_doc.get("status") == 425:
            # Host stage gate held: stop current turn cleanly!
            return 0
        assert adv_rc == 0, (adv_rc, adv_doc)

        if cur_wave == 5 and adv_doc.get("converged"):
            frc, fdoc = run_cli("finalize")
            assert frc == 0, (frc, fdoc)
            report = {
                "task_id": "m01-fin-20-fyzev",
                "final_active_lots": act_map,
                "retired_lots": sorted(retired),
                "registry_totals_tonnes": reg_tot,
                "wave_grand_totals_tonnes": {
                    str(w): st["wave_history"][str(w)]["grand_total"] for w in range(1, 6)
                },
                "grand_total_tonnes": sum(reg_tot.values()),
                "retroactive_net_delta_tonnes": st["retro_net_delta"],
                "registry_seal": fdoc["registry_seal"],
            }
            (WORKSPACE / "carbon_clearing_report.json").write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            ledger_path.unlink(missing_ok=True)
            return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
