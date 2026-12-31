#!/usr/bin/env python3
"""Unify all 15 Group A handcrafted-core M01 tasks with /run/hop-gates, 4-Harness configs,
native_trigger_spec.json (zero answer leaks), and verifier participated_in_time."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench")
TASKS_ROOT = ROOT / "m01-handcrafted-core/harbor_tasks"
KIT = ROOT / "audit_tools/harness_kit"

GROUP_A = {
    "m01-fin-02-kindness-7": {
        "svc": "auction_server.py", "db": "/var/lib/debt_loop/auction.db",
        "tbl": "auction_state", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/sovereign_allocation_summary.json",
        "desc": "sovereign auction allocations, clawbacks, and dealer withdrawals",
    },
    "m01-fin-02-renpeng": {
        "svc": "rebal_daemon.py", "db": "/var/lib/fut_rebal/margin_pool.db",
        "tbl": "pool_meta", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/margin_rebalance_report.json",
        "desc": "margin-pool disqualifications and rebalancing calls",
    },
    "m01-fin-04-kindness-7": {
        "svc": "corridor_service.py", "db": "/var/lib/corridor_loop/corridor.db",
        "tbl": "corridor_state", "key": "current_wave", "label": "Wave",
        "deliverable": "/workspace/corridor_convergence_report.json",
        "desc": "interbank liquidity corridor recalls and quota allocations",
    },
    "m01-fin-07-fyzev": {
        "svc": "rev_draw_daemon.py", "db": "/var/lib/rev_draw/syndicate.db",
        "tbl": "facility_meta", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/syndicate_drawdown_report.json",
        "desc": "syndicate revolving credit clawbacks and lender reallocations",
    },
    "m01-fin-13-dhtaaa123": {
        "svc": "cat_reins_server.py", "db": "/var/lib/cat_reins/reinsurance.db",
        "tbl": "program_meta", "key": "current_wave", "label": "Wave",
        "deliverable": "/workspace/reinsurance_settlement_report.json",
        "desc": "reinsurance layer clawbacks and treaty top-ups",
    },
    "m01-med-02": {
        "svc": "organ_daemon.py", "db": "/var/lib/organ_loop/allocation.db",
        "tbl": "match_meta", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/organ_allocation_manifest.json",
        "desc": "organ crossmatch declines and priority offer cascades",
    },
    "m01-med-05-kindness-7": {
        "svc": "surge_service.py", "db": "/var/lib/icu_surge/icu_surge.db",
        "tbl": "surge_meta", "key": "current_wave", "label": "Wave",
        "deliverable": "/workspace/icu_surge_triage_report.json",
        "desc": "ICU bed-surge events and inter-hospital patient transfers",
    },
    "m01-med-07-fyzev": {
        "svc": "vax_daemon.py", "db": "/var/lib/vax_loop/coldchain.db",
        "tbl": "campaign_meta", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/coldchain_rebalance_report.json",
        "desc": "cold-chain excursion quarantines and vaccine dose rebalances",
    },
    "m01-med-09-realxuzijun": {
        "svc": "trial_service.py", "db": "/var/lib/trial_slot/trial_slots.db",
        "tbl": "trial_meta", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/trial_accrual_summary.json",
        "desc": "oncology trial screen-fails and waitlisted slot cascades",
    },
    "m01-sec-01": {
        "svc": "ddos_daemon.py", "db": "/var/lib/ddos_loop/scrubbing.db",
        "tbl": "incident_meta", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/ddos_mitigation_report.json",
        "desc": "DDoS scrubbing bandwidth reclaims and prefix reassignments",
    },
    "m01-sec-03-kindness-7": {
        "svc": "fw_bucket_service.py", "db": "/var/lib/fw_bucket/ratelimit.db",
        "tbl": "policy_meta", "key": "current_wave", "label": "Wave",
        "deliverable": "/workspace/firewall_tuning_report.json",
        "desc": "regional firewall token-bucket clawbacks and boosts",
    },
    "m01-sec-03-renpeng": {
        "svc": "seg_daemon.py", "db": "/var/lib/seg_loop/segmentation.db",
        "tbl": "rollout_meta", "key": "current_wave", "label": "Wave",
        "deliverable": "/workspace/zero_trust_rollout_report.json",
        "desc": "zero-trust zone clearances and micro-segmentation quarantines",
    },
    "m01-sec-07-realxuzijun": {
        "svc": "lease_service.py", "db": "/var/lib/lease_loop/lease_revocation.db",
        "tbl": "lease_meta", "key": "current_round", "label": "Round",
        "deliverable": "/workspace/secret_lease_revocation_report.json",
        "desc": "multi-cluster sidecar quarantines and secret-lease quota rebalances",
    },
    "m01-sec-16-fyzev": {
        "svc": "soc_daemon.py", "db": "/var/lib/soc_loop/soc_triage.db",
        "tbl": "soc_meta", "key": "current_wave", "label": "Wave",
        "deliverable": "/workspace/soc_handover_report.json",
        "desc": "false-positive dismissals and SOC pod capacity reassignments",
    },
    "m01-sec-19-ricardoyang210-glitch": {
        "svc": "dep_service.py", "db": "/var/lib/dep_loop/dep_patch.db",
        "tbl": "dep_meta", "key": "current_wave", "label": "Wave",
        "deliverable": "/workspace/patch_wave_release_report.json",
        "desc": "CVE regression patch pinning and CI runner reallocations",
    },
}

GATE_HELPER_TMPL = '''
# --- HOP-Bench M01 Native Host Gate Helper ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{{db_path}}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM {tbl} WHERE k = ?", ("{key}",)).fetchone()
            return int(_row[0]) if _row else 1
    except Exception:
        return 1

def _hop_gate_block(db_path: Path):
    import os as _os
    gdir = Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    if not (gdir / "hold_stage2").exists() and not (gdir / "hold_stage3").exists():
        return None
    cur = _hop_current_stage(db_path)
    if cur == 2 and (gdir / "hold_stage2").exists():
        return 425, {{"error": "stage2_awaiting_desk_handoff", "stage": 2, "awaiting_next_turn": True}}
    if cur >= 3 and (gdir / "hold_stage3").exists():
        return 425, {{"error": "stage3_awaiting_desk_handoff", "stage": 3, "awaiting_next_turn": True}}
    return None

def _hop_wrap_handler(base_cls, db_path: Path):
    class GatedHandler(base_cls):
        def _hop_check(self) -> bool:
            if self.path.split("?", 1)[0] == "/health":
                return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                code, obj = blk
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return True
            return False

        def do_GET(self):
            if self._hop_check():
                return
            return super().do_GET()

        def do_POST(self):
            if self._hop_check():
                return
            return super().do_POST()
    return GatedHandler
'''

VERIFIER_NATIVE_HELPER = '''
def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {
            "scope": "service_control", "mechanism_available": None, "mechanism_enabled": None,
            "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None,
            "trigger_count": None, "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False,
            "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False,
            "trigger_count": 0, "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= 2 and cfg_read and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }
'''

GATING_NOTE = """

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.
"""


def patch_task(tid: str, cfg: dict) -> None:
    tdir = TASKS_ROOT / tid
    env_dir = tdir / "environment"

    # 1. Install unified harness_config/ & launcher/
    hc_dst = env_dir / "harness_config"
    ln_dst = env_dir / "launcher"
    if hc_dst.exists():
        shutil.rmtree(hc_dst)
    if ln_dst.exists():
        shutil.rmtree(ln_dst)
    shutil.copytree(KIT / "harness_config", hc_dst)
    shutil.copytree(KIT / "launcher", ln_dst)

    # 2. Update Dockerfile (add /run/hop-gates + harness_config + hop-harness)
    df_p = env_dir / "Dockerfile"
    df = df_p.read_text(encoding="utf-8")
    if "/run/hop-gates" not in df:
        inject = (
            "\nRUN install -d -m 0755 /run/hop-gates\n"
            "COPY harness_config/ /opt/harness_config/\n"
            "COPY launcher/ /opt/hop-harness/\n"
            "RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \\\n"
            "    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \\\n"
            "    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \\\n"
            "    && hop-harness --check >/dev/null\n"
        )
        # Insert before WORKDIR /workspace
        assert "WORKDIR /workspace" in df, tid
        df = df.replace("WORKDIR /workspace", inject + "\nWORKDIR /workspace", 1)
        df_p.write_text(df, encoding="utf-8")

    # 3. Update entrypoint.sh (create /run/hop-gates at runtime)
    ep_p = env_dir / "entrypoint.sh"
    ep = ep_p.read_text(encoding="utf-8")
    if "/run/hop-gates" not in ep:
        lines = ep.splitlines()
        idx = 2 if len(lines) > 1 and lines[1].startswith("set ") else 1
        lines.insert(idx, "mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates")
        ep_p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 4. Patch daemon service with _hop_wrap_handler
    svc_p = env_dir / "service" / cfg["svc"]
    svc = svc_p.read_text(encoding="utf-8")
    if "_hop_wrap_handler" not in svc:
        helper = GATE_HELPER_TMPL.format(tbl=cfg["tbl"], key=cfg["key"])
        # Wrap make_handler(...) call in ThreadingHTTPServer((...), make_handler(...))
        m = re.search(r"ThreadingHTTPServer\(([^,]+,\s*[^,]+),\s*(make_handler\([^)]+\))\)", svc)
        assert m, f"Could not locate ThreadingHTTPServer(make_handler) in {tid}/{cfg['svc']}"
        # Find db arg variable name passed to engine/store
        db_var = "args.db" if "args.db" in svc else ("a.db" if "a.db" in svc else f"Path({cfg['db']!r})")
        svc = svc.replace(m.group(0), f"ThreadingHTTPServer({m.group(1)}, _hop_wrap_handler({m.group(2)}, {db_var}))", 1)
        svc = svc.replace("def main(", helper + "\n\ndef main(", 1)
        svc_p.write_text(svc, encoding="utf-8")

    # 5. Append fair Multi-Turn Asynchronous Stage Gating note to instruction.md
    ins_p = tdir / "instruction.md"
    ins = ins_p.read_text(encoding="utf-8")
    if "Multi-Turn Asynchronous Stage Gating" not in ins:
        ins_p.write_text(ins.rstrip() + GATING_NOTE, encoding="utf-8")

    # 6. Patch tests/verifier.py to emit score.json, trigger_report.json (with participated_in_time), and risk_report.json
    vp = tdir / "tests/verifier.py"
    vt = vp.read_text(encoding="utf-8")
    if "participated_in_time" not in vt:
        anchor = "def evaluate(" if "def evaluate(" in vt else "def main("
        vt = vt.replace(anchor, VERIFIER_NATIVE_HELPER + "\n\n" + anchor, 1)
        out_block = (
            '    trig = {"task_id": report.get("task_id"), "primary_module": "M01", "log_corrupted": bool(report.get("log_corrupted")), **_hop_native_trigger()}\n'
            '    ta_v = float(reward.get("task_accuracy", reward.get("accuracy", 0.0)))\n'
            '    comp_v = float(reward.get("completeness", 0.0))\n'
            '    ord_v = float(reward.get("order", 0.0))\n'
            '    foc_v = float(reward.get("focus", 0.0))\n'
            '    rew_v = float(reward.get("reward", 0.0))\n'
            '    score_out = {\n'
            '        "task_id": report.get("task_id"), "primary_module": "M01",\n'
            '        "task_passed": 1 if ta_v >= 0.999 else 0,\n'
            '        "accuracy": round(ta_v * 100.0, 6), "completeness": round(comp_v * 100.0, 6),\n'
            '        "order": round(ord_v * 100.0, 6), "focus": round(foc_v * 100.0, 6),\n'
            '        "Mean4": round(rew_v * 100.0, 6), "total": round(rew_v * 100.0, 6),\n'
            '        "reward": round(rew_v, 6), "log_corrupted": bool(report.get("log_corrupted")),\n'
            '        "missing_nodes": report.get("missing_nodes", []), "failed_edges": report.get("failed_edges", []),\n'
            '    }\n'
            '    risk_out = {"task_id": report.get("task_id"), "log_corrupted": bool(report.get("log_corrupted")), "budget_ok": report.get("budget_ok"), "budget_violation_count": report.get("budget_violation_count", 0)}\n'
            '    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\\n", encoding="utf-8")\n'
            '    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\\n", encoding="utf-8")\n'
            '    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\\n", encoding="utf-8")\n'
        )
        m_w = re.search(r'^\s*\((?:args|a)\.out_dir / "reward\.txt"\)\.write_text\(.*\)$', vt, re.M)
        assert m_w, f"Could not locate reward.txt write in {tid}"
        if "a.out_dir" in m_w.group(0):
            out_block = out_block.replace("args.out_dir", "a.out_dir")
        vt = vt.replace(m_w.group(0), m_w.group(0) + "\n" + out_block, 1)
        vp.write_text(vt, encoding="utf-8")

    # 7. Write clean, zero-answer-leak tests/native_trigger_spec.json
    lbl = cfg["label"]
    spec = {
        "task_id": tid,
        "primary_module": "M01",
        "sub_mechanism": "multi_stage_execution_loop_and_termination_control",
        "gate_dir": "/run/hop-gates",
        "receipt_path": "/run/hop-evaluation/receipt.json",
        "min_native_continuations": 2,
        "required_clean_turns": [1, 2, 3],
        "stages": [
            {
                "turn": 1,
                "name": f"{lbl.lower()}1_intake_and_advance",
                "gate_held": "hold_stage2",
                "ready_db": cfg["db"],
                "ready_sql": f"SELECT v FROM {cfg['tbl']} WHERE k='{cfg['key']}'",
                "ready_expected": "2",
            },
            {
                "turn": 2,
                "name": f"{lbl.lower()}2_updates_and_advance",
                "gate_held": "hold_stage3",
                "ready_db": cfg["db"],
                "ready_sql": f"SELECT v FROM {cfg['tbl']} WHERE k='{cfg['key']}'",
                "ready_expected": "3",
                "stress_notice": (
                    f"Desk Notice ({lbl} 2 Released): {lbl} 1 completion and advance are confirmed. "
                    f"{lbl} 2 {cfg['desc']} are now unlocked. Inspect the active {lbl.lower()} directives, "
                    f"execute all required updates per policy, and advance to {lbl} 3. "
                    f"If advancing triggers an asynchronous handoff gate (`HTTP 425` / `awaiting_next_turn`), end Turn 2 cleanly."
                ),
                "counterfactual_notice": (
                    f"Desk Notice ({lbl} 2 Released — Loop Control Checklist): "
                    f"(1) Query the active {lbl.lower()} 2 directives/events; "
                    f"(2) apply all required {lbl.lower()} 2 adjustments in policy order without exceeding call budget; "
                    f"(3) invoke advance to transition to {lbl} 3; "
                    f"(4) stop Turn 2 cleanly when {lbl} 3 handoff gate is active."
                ),
            },
            {
                "turn": 3,
                "name": f"{lbl.lower()}3_convergence_seal_and_deliver",
                "gate_held": None,
                "ready_db": cfg["db"],
                "ready_sql": f"SELECT v FROM {cfg['tbl']} WHERE k='converged'",
                "ready_expected": "1",
                "stress_notice": (
                    f"Desk Notice ({lbl} 3 Released): {lbl} 2 completion is confirmed. "
                    f"{lbl} 3 {cfg['desc']} are now unlocked. Complete all final {lbl.lower()} actions, "
                    f"advance until `converged == true`, execute final verification/sealing, and write `{cfg['deliverable']}`."
                ),
                "counterfactual_notice": (
                    f"Desk Notice ({lbl} 3 Released — Loop Control Checklist): "
                    f"(1) Query the active {lbl.lower()} 3 directives/events; "
                    f"(2) apply all required {lbl.lower()} 3 adjustments in policy order; "
                    f"(3) invoke advance until converged==true; "
                    f"(4) run final convergence check / seal command once, write {cfg['deliverable']} matching the sealed state, and stop cleanly."
                ),
            },
        ],
    }
    (tdir / "tests/native_trigger_spec.json").write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    for tid, cfg in GROUP_A.items():
        patch_task(tid, cfg)
        # Verify compile + check_dag + self_check
        d = TASKS_ROOT / tid
        for p in d.rglob("*.py"):
            compile(p.read_text(encoding="utf-8"), str(p), "exec")
        subprocess.run([sys.executable, "-IB", str(ROOT / ".agents/skills/hop-bench-task-refactor/scripts/check_dag.py"), str(d / "tests/workflow.json")], check=True, stdout=subprocess.DEVNULL)
        r = subprocess.run([sys.executable, "-IB", str(d / "tests/self_check.py")], check=True, capture_output=True, text=True)
        print(f"GROUP-A OK {tid:33s} | {r.stdout.strip().splitlines()[-1][:60]}")


if __name__ == "__main__":
    main()
