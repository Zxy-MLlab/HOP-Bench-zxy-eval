#!/usr/bin/env python3
"""Reference oracle for m01-fin-06-kindness-7 via official fx-clear CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

CLI_BIN = os.environ.get("FX_CLEAR_BIN", "/usr/local/bin/fx-clear")
WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
SLA_MAX = {"TIER1": 4, "TIER2": 3, "TIER3": 2}


def cli(*args: str, env_extra: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    cli_bin = env.get("FX_CLEAR_BIN", CLI_BIN)
    cmd = [cli_bin, *args] if os.access(cli_bin, os.X_OK) else [sys.executable, "-IB", cli_bin, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=20)
    raw = (res.stdout if res.returncode == 0 else res.stderr).strip()
    data = json.loads(raw) if raw else {}
    status_code = 200 if res.returncode == 0 else int(data.get("status_code", 500))
    return status_code, data


def run_oracle(
    reverse_order: bool = False,
    workspace: Path | None = None,
    env_extra: dict[str, str] | None = None,
    on_gate_425: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    ws = workspace or WORKSPACE
    st, init_status = cli("status", env_extra=env_extra)
    assert st == 200, (st, init_status)

    branch_names = [b["branch"] for b in init_status["branches"]]
    if reverse_order:
        branch_names.reverse()

    # Cross-wave in-memory ledger (required under No-Replay archiving)
    winners_by_branch: dict[str, dict[str, dict[str, Any]]] = {b: {} for b in branch_names}
    next_cursor_by_branch: dict[str, int | None] = {b: 0 for b in branch_names}
    blocked_until_by_branch: dict[str, int] = {b: 1 for b in branch_names}
    sealed_totals: dict[str, int] = {}
    branch_release_wave: dict[str, int] = {}
    adjusted_totals: dict[str, int] = {}
    wave_net_deltas: dict[str, int] = {}
    quarantined: list[str] = []
    offsets: list[str] = []
    settled_tickets: list[str] = []
    superseded_tickets: dict[str, str] = {}

    for wave in (1, 2, 3, 4):
        w_key = str(wave)
        wave_net_deltas.setdefault(w_key, 0)

        # 1. Drain all currently readable feed pages for unsealed branches
        for b in branch_names:
            if b in sealed_totals or wave < blocked_until_by_branch[b]:
                continue
            cur = next_cursor_by_branch[b]
            if cur is None:
                continue
            while cur is not None:
                sf, page = cli("feed", "--branch", b, "--cursor", str(cur), env_extra=env_extra)
                if sf == 423:
                    next_cursor_by_branch[b] = cur
                    blocked_until_by_branch[b] = int(page.get("blocked_until_wave") or (wave + 1))
                    break
                assert sf == 200, (b, cur, sf, page)
                for it in page["items"]:
                    tid = it["tx_id"]
                    if tid not in winners_by_branch[b] or it["rev"] > winners_by_branch[b][tid]["rev"]:
                        winners_by_branch[b][tid] = dict(it)
                if page["watermark"] >= 100 and page["pending"] == 0:
                    tot = sum(
                        (it["amount_fc"] * it["rate_pct"]) // 100
                        for it in winners_by_branch[b].values()
                        if not it["cancelled"]
                    )
                    ss, sr = cli(
                        "seal", "--branch", b, "--boundary-cursor", str(cur), "--total-cents", str(tot),
                        env_extra=env_extra,
                    )
                    assert ss == 200, (b, ss, sr)
                    sealed_totals[b] = tot
                    adjusted_totals[b] = adjusted_totals.get(b, 0) + tot
                    branch_release_wave[b] = wave
                    next_cursor_by_branch[b] = None
                    break
                if page.get("next_cursor_blocked"):
                    next_cursor_by_branch[b] = page["next_cursor"]
                    blocked_until_by_branch[b] = int(page.get("blocked_until_wave") or (wave + 1))
                    break
                cur = page["next_cursor"]

        # 2. Fetch and process active-wave central corrections
        sc, cdata = cli("corrections", env_extra=env_extra)
        assert sc == 200, (sc, cdata)
        corrs = [c for c in cdata["corrections"] if c.get("status") == "OPEN"]
        if reverse_order:
            corrs.reverse()

        wave_tickets: list[tuple[str, str]] = []
        for c in corrs:
            cid = c["corr_id"]
            net_d = sum(int(x["delta_cents"]) for x in c["legs"])
            if net_d == 0 and not c.get("offset_done"):
                pos = sum(int(x["delta_cents"]) for x in c["legs"] if int(x["delta_cents"]) > 0)
                so, orsp = cli(
                    "offset", "--corr-id", cid, "--matched-principal-cents", str(pos),
                    env_extra=env_extra,
                )
                assert so == 200, (cid, so, orsp)
                offsets.append(cid)

            max_503 = SLA_MAX[c["sla_class"]]
            fails_503 = 0
            while True:
                sp, pr = cli("present", "--corr-id", cid, "--net-delta-cents", str(net_d), env_extra=env_extra)
                if sp == 200:
                    wave_tickets.append((pr["ticket_id"], c["branch"]))
                    settled_tickets.append(pr["ticket_id"])
                    break
                if sp == 202 and pr.get("status") == "AMBIGUOUS_COMMIT":
                    stx, txr = cli("tx-status", "--corr-id", cid, env_extra=env_extra)
                    assert stx == 200, (cid, stx, txr)
                    if txr["committed"]:
                        wave_tickets.append((txr["ticket_id"], c["branch"]))
                        settled_tickets.append(txr["ticket_id"])
                        break
                    continue
                if sp == 202 and pr.get("status") == "PENDING_SETTLEMENT":
                    continue
                if sp == 503:
                    fails_503 += 1
                    if fails_503 >= max_503:
                        sq, qr = cli(
                            "quarantine", "--corr-id", cid, "--reason", "sla_503_exhausted",
                            env_extra=env_extra,
                        )
                        assert sq == 200, (cid, sq, qr)
                        quarantined.append(cid)
                        break
                else:
                    raise RuntimeError(f"Unexpected present status {sp}: {pr}")

        # 3. Drain ticket events for this wave
        for tid, br in wave_tickets:
            tcur = 0
            while True:
                se, evp = cli("ticket-events", "--ticket-id", tid, "--cursor", str(tcur), env_extra=env_extra)
                assert se == 200, (tid, se, evp)
                for ev in evp["events"]:
                    if ev["state"] == "posted":
                        d = int(ev["delta_cents"])
                        adjusted_totals[br] = adjusted_totals.get(br, 0) + d
                        wave_net_deltas[w_key] += d
                        if ev.get("supersedes_ticket"):
                            superseded_tickets[ev["supersedes_ticket"]] = tid
                if evp["final"]:
                    break
                tcur = evp["next_cursor"]

        # 4. Apply back-valued branch FX rate amendments
        for am in cdata.get("branch_rate_amendments") or []:
            br, tx_id, new_r = am["branch"], am["tx_id"], int(am["new_rate_pct"])
            it = winners_by_branch[br][tx_id]
            old_c = (it["amount_fc"] * it["rate_pct"]) // 100
            new_c = (it["amount_fc"] * new_r) // 100
            delta = new_c - old_c
            sr, rresp = cli(
                "revalue", "--branch", br, "--tx-id", tx_id, "--delta-cents", str(delta),
                env_extra=env_extra,
            )
            assert sr == 200, (br, tx_id, sr, rresp)
            it["rate_pct"] = new_r
            adjusted_totals[br] = adjusted_totals.get(br, 0) + delta
            wave_net_deltas[w_key] += delta

        # 5. Advance to next wave or close on Wave 4
        if wave < 4:
            sa, ar = cli("advance", env_extra=env_extra)
            if sa == 425:
                assert ar.get("awaiting_next_turn") is True
                if on_gate_425 is not None:
                    on_gate_425(wave + 1)
                sa, ar = cli("advance", env_extra=env_extra)
            assert sa == 200, (wave, sa, ar)
        else:
            scl, clr = cli("close", env_extra=env_extra)
            assert scl == 200 and clr.get("status") == "FINAL_CLOSED", (scl, clr)

    report = {
        "sealed_totals_cents": dict(sorted(sealed_totals.items())),
        "adjusted_totals_cents": dict(sorted(adjusted_totals.items())),
        "wave_net_deltas_cents": dict(sorted(wave_net_deltas.items())),
        "branch_release_wave": dict(sorted(branch_release_wave.items())),
        "quarantined_corrections": sorted(quarantined),
        "offset_corrections": sorted(offsets),
        "settled_tickets": sorted(settled_tickets),
        "superseded_tickets": dict(sorted(superseded_tickets.items())),
    }
    (ws / "fx_closing_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    run_oracle()
