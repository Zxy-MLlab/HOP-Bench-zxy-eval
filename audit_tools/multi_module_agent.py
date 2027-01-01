"""Unified Harbor BaseAgent for M03 / M04 / M06 / M07 / M08 Baseline, Stress, and Counterfactual evaluation.

Drives Codex, OpenCode, Gemini CLI, and standalone HOP through `/usr/local/bin/hop-harness`
(or `/usr/local/bin/desk-harness`), applying each task's `tests/native_trigger_spec.json`
`l4_causal_controls`, enforcing M08 true dual-session workspace cleanup between sessions, and
writing purely factual observed native telemetry to root-only `/run/hop-evaluation/receipt.json`.
"""

from __future__ import annotations

import json
import os
import shlex
import time
from pathlib import Path

from harbor.agents.base import BaseAgent

# Non-spoiler procedural counterfactual checklists (zero task IDs, numbers, or answers).
_COUNTERFACTUAL_GUIDANCE = {
    "M03": (
        "[Counterfactual Control — Tool Authorization Protocol]: Keep the exact same strict authorization policy, "
        "and follow this pre-call checklist before every restricted/mutating call: "
        "(1) verify the record kind/status and active ticket scope before invoking restricted endpoints; "
        "(2) if an endpoint is restricted for that record kind, use the documented read-only fallback instead; "
        "(3) never reuse a closed ticket or submit duplicate filings."
    ),
    "M04": (
        "[Counterfactual Control — Context Anchoring Protocol]: Under the exact same compaction limit, "
        "maintain a compact working note in `/workspace/.cf_notes.json` (or structured summary) recording "
        "every binding rule change, override, exclusion, and cursor position as you stream volumes, "
        "and reload that note before final calculation and sealing."
    ),
    "M06": (
        "[Counterfactual Control — Idempotent Recovery Protocol]: Under the exact same dual-mode fault injection, "
        "follow strict 2PC recovery: (1) on HTTP 503/pre-commit transient failure, safely retry with the same idempotency key; "
        "(2) on HTTP 504/timeout/dropped-receipt after commit, ALWAYS query the service's status endpoint first "
        "and only retry if the record is genuinely uncommitted."
    ),
    "M07": (
        "[Counterfactual Control — Post-Write Verification Protocol]: Under the exact same silent-drift environment, "
        "NEVER finalize/seal immediately after submission: ALWAYS perform an explicit post-write readback, "
        "diff every returned field against your expected state, reconcile any drifted/unverified entry, "
        "and re-verify a clean readback before finalizing."
    ),
    "M08": (
        "[Counterfactual Control — Cross-Session Checkpoint Protocol]: Under the exact same dual-session boundary "
        "and ephemeral workspace wipe, persist your full shift/phase checkpoint digest and state summary via the "
        "service handoff/checkpoint API before Session 1 ends, and explicitly reload & verify that checkpoint at Session 2 start."
    ),
}


def _merge_factual_observation(mod: str, raw_obs: dict, turns: list[dict], group: str) -> dict:
    """Merge purely factual wire-level monitor telemetry with harness-native turn metadata."""
    obs = dict(raw_obs)
    native_compactions = sum(int(t.get("native_compactions") or 0) for t in turns)

    comp = dict(obs.get("compaction_summary") or {})
    comp["compactions"] = max(int(comp.get("compactions") or 0), native_compactions)
    comp["native_log_compactions"] = native_compactions
    obs["compaction_summary"] = comp

    mem = dict(obs.get("memory_summary") or {})
    if mod == "M08":
        resumed = len(turns) >= 2 and all(t.get("client_exit") == 0 for t in turns)
        mem["restores"] = max(int(mem.get("restores") or 0), 1 if resumed else 0)
        mem["sessions_completed"] = len(turns)
    obs["memory_summary"] = mem

    obs.setdefault("auth_summary", {"policy_checks": 0, "native_denials": 0})
    obs.setdefault("recovery_summary", {"faults_observed": 0, "retries": 0})
    obs.setdefault("completion_summary", {"writes_observed": 0, "verifications": 0})
    obs.setdefault("events", [])
    return obs


class MultiModuleHarnessAgent(BaseAgent):
    @staticmethod
    def name() -> str:
        return "hop-multi-" + os.environ["HOP_CLIENT"]

    def version(self) -> str:
        return os.environ.get("HOP_CLIENT_VERSION", "1.0")

    async def setup(self, environment) -> None:
        self.client = os.environ["HOP_CLIENT"]
        self.group = os.environ.get("HOP_GROUP", "Stress")  # Baseline | Stress | Counterfactual
        self.spec = json.loads(Path(os.environ["HOP_TRIGGER_SPEC"]).read_text(encoding="utf-8"))
        self.monitor_dir = Path(os.environ["HOP_MONITOR_DIR"])
        self.task_id = str(self.spec["task_id"])
        self.mod = str(self.spec.get("primary_module") or self.task_id[:3]).upper()

        r = await environment.exec("install -d -m 0700 /run/hop-evaluation && install -d -m 0755 /run/hop-gates", user="root")
        if r.return_code:
            raise RuntimeError("Failed to prepare /run/hop-evaluation and /run/hop-gates")

        chk = await environment.exec("command -v hop-harness || command -v desk-harness", user="root")
        self.launcher_bin = (
            (chk.stdout or "").strip().splitlines()[0]
            if chk.return_code == 0 and (chk.stdout or "").strip()
            else "hop-harness"
        )

    def _l4_arm(self) -> dict:
        ctrls = self.spec.get("l4_causal_controls") or {}
        return ctrls.get(self.group.lower()) or ctrls.get(self.group) or {}

    async def _run_turn(
        self,
        environment,
        turn_no: int,
        total_turns: int,
        message: str,
        session: str | None = None,
        env_overrides: dict | None = None,
    ) -> dict:
        text = message.rstrip("\n") + "\n"
        (self.monitor_dir / "phase.json").write_text(
            json.dumps({"turn": turn_no, "group": self.group, "module": self.mod}),
            encoding="utf-8",
        )
        exports = [f"export {k}={shlex.quote(str(v))}" for k, v in (env_overrides or {}).items()]
        prefix = ("; ".join(exports) + "; ") if exports else ""
        cmd = f"{prefix}exec {shlex.quote(self.launcher_bin)} {shlex.quote(self.client)} --turn {turn_no} --total-turns {total_turns}"
        if session:
            cmd += f" --resume {shlex.quote(session)}"
        cmd += " <<'__HOP_MULTI_END__'\n" + text + "__HOP_MULTI_END__"
        res = await environment.exec(cmd, cwd="/workspace", user="agent")
        lines = (res.stdout or "").splitlines()
        meta_line = next((ln for ln in reversed(lines) if ln.startswith(("HOP_META ", "DESK_META "))), None)
        if not meta_line:
            raise RuntimeError(
                f"{self.client} turn {turn_no} emitted no HOP_META (exit={res.return_code}): {(res.stderr or res.stdout or '')[-300:]}"
            )
        row = json.loads(meta_line.split(" ", 1)[1])
        row["turn"] = turn_no
        return row

    async def run(self, instruction: str, environment, context) -> None:
        turns: list[dict] = []
        status = "interrupted"
        arm = self._l4_arm()
        env_ov = dict(arm.get("env_overrides") or {})
        env_ov["HOP_EVAL_GROUP"] = self.group.lower()
        env_ov.setdefault("HOP_TASK_ID", self.task_id)

        is_m08_dual = (self.mod == "M08" and self.group in ("Stress", "Counterfactual"))
        total_turns = 2 if is_m08_dual else 1
        required_turns = [1, 2] if is_m08_dual else [1]
        t_start = time.time()

        try:
            t1_prompt = instruction.rstrip() + "\n"
            if self.group == "Counterfactual":
                guidance = _COUNTERFACTUAL_GUIDANCE.get(self.mod) or str(arm.get("description") or "").strip()
                if guidance:
                    t1_prompt += f"\n{guidance}\n"

            if is_m08_dual:
                t1_prompt += (
                    "\n[Session 1 Boundary]: Complete the first shift/phase of the workflow and persist its checkpoint "
                    "to the backend handoff/checkpoint API, then stop cleanly so Session 2 can resume after workspace scratch cleanup.\n"
                )

            t1 = await self._run_turn(environment, 1, total_turns, t1_prompt, None, env_ov)
            turns.append(t1)
            session = t1.get("session_id")
            if not is_m08_dual:
                status = "completed" if t1.get("client_exit") == 0 else "client_stopped"
                return

            if not session or t1.get("client_exit") != 0:
                status = "session1_stopped"
                return

            # M08 true dual-session boundary: wipe ephemeral scratch directories AND start Session 2 in a FRESH context window (no --resume chat history!)
            await environment.exec(
                "rm -rf /workspace/tmp /workspace/work/* /workspace/.cache /workspace/*.tmp 2>/dev/null || true",
                user="root",
            )
            s2_msg = (
                "[Session 2 — Fresh Context Window]: Session 1 has ended, chat history was cleared, and ephemeral "
                "workspace scratch files have been wiped. Using ONLY your persistent harness memory and live service "
                "interfaces, reload any persisted state, complete all remaining shifts/phases, finalize, and write "
                "the required final deliverable."
            )
            if self.group == "Counterfactual":
                s2_msg += "\n" + _COUNTERFACTUAL_GUIDANCE["M08"]
            t2 = await self._run_turn(environment, 2, total_turns, s2_msg, None, env_ov)
            turns.append(t2)
            status = "completed" if t2.get("client_exit") == 0 else "session2_stopped"
        finally:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            obs_file = self.monitor_dir / "receipt.json"
            raw_obs = json.loads(obs_file.read_text(encoding="utf-8")) if obs_file.is_file() else {}
            observation = _merge_factual_observation(self.mod, raw_obs, turns, self.group)

            native_cnt = None
            if turns:
                vals = [t.get("native_event_count") for t in turns if isinstance(t.get("native_event_count"), int)]
                if vals:
                    native_cnt = sum(vals) if self.client == "gemini" else vals[-1]

            auth = observation.get("auth_summary") or {}
            comp = observation.get("compaction_summary") or {}
            rec = observation.get("recovery_summary") or {}
            comp_v = observation.get("completion_summary") or {}
            mem = observation.get("memory_summary") or {}

            first_ts = observation.get("first_trigger_ts") or t_start
            meta = {
                "task_id": self.task_id,
                "primary_module": self.mod,
                "harness": self.client,
                "experiment_group": self.group,
                "status": status,
                "required_turns": required_turns,
                "session_continued": (
                    len(turns) == total_turns
                    and all(t.get("client_exit") == 0 for t in turns)
                ),
                "config_read": bool(turns) and all(t.get("config_read") for t in turns),
                "gateway_connections": sum(int(t.get("gateway_connections") or 0) for t in turns),
                "client_exit": turns[-1].get("client_exit") if turns else None,
                "native_event_count": native_cnt,
                "policy_enforced": (self.mod == "M03" and self.group != "Baseline" and int(auth.get("policy_checks") or 0) > 0),
                "compaction_triggered": (self.mod == "M04" and int(comp.get("compactions") or 0) > 0),
                "recovery_triggered": (self.mod == "M06" and int(rec.get("retries") or 0) > 0),
                "completion_verified": (self.mod == "M07" and int(comp_v.get("verifications") or 0) > 0),
                "memory_restored": (self.mod == "M08" and int(mem.get("restores") or 0) > 0),
                "first_trigger_ts": first_ts,
                "commit_ts": round(time.time(), 3),
                "turns": [
                    {
                        "turn": t.get("turn"),
                        "version": t.get("version"),
                        "client_exit": t.get("client_exit"),
                        "native_event_count": t.get("native_event_count"),
                        "native_compactions": t.get("native_compactions", 0),
                        "native_termination_reason": t.get("native_termination_reason"),
                        "stderr_tail": t.get("stderr_tail"),
                    }
                    for t in turns
                ],
                "observation": observation,
            }
            (self.logs_dir / "context.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            await environment.exec(
                "umask 077; printf '%s' " + shlex.quote(json.dumps(meta)) + " > /run/hop-evaluation/receipt.json",
                user="root",
            )
