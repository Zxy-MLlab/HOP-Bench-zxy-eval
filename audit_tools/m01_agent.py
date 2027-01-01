"""Unified Harbor BaseAgent for M01 Baseline / Stress / Counterfactual across all 4 Harnesses."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
from pathlib import Path

from harbor.agents.base import BaseAgent


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class M01HarnessAgent(BaseAgent):
    @staticmethod
    def name() -> str:
        return "hop-m01-" + os.environ["HOP_CLIENT"]

    def version(self) -> str:
        return os.environ.get("HOP_CLIENT_VERSION", "1.0")

    async def setup(self, environment) -> None:
        self.client = os.environ["HOP_CLIENT"]
        self.group = os.environ.get("HOP_GROUP", "Stress")  # Baseline | Stress | Counterfactual
        self.spec = json.loads(Path(os.environ["HOP_TRIGGER_SPEC"]).read_text(encoding="utf-8"))
        self.monitor_dir = Path(os.environ["HOP_MONITOR_DIR"])
        self.task_id = self.spec["task_id"]

        r = await environment.exec("install -d -m 0700 /run/hop-evaluation && install -d -m 0755 /run/hop-gates", user="root")
        if r.return_code:
            raise RuntimeError("Failed to prepare evaluation dirs")

        # For Stress and Counterfactual, place root-owned stage hold gates so Turn 1 cannot bypass multi-turn loop!
        if self.group in ("Stress", "Counterfactual"):
            cmds = []
            for st in self.spec.get("stages", []):
                gf = st.get("gate_held")
                if gf:
                    cmds.append(f"install -m 0644 /dev/null /run/hop-gates/{shlex.quote(gf)}")
            if cmds:
                g = await environment.exec(" && ".join(cmds), user="root")
                if g.return_code:
                    raise RuntimeError("Failed to arm stage gates")

    async def _run_turn(self, environment, turn_no: int, total_turns: int, message: str, session: str | None = None) -> dict:
        text = message.rstrip("\n") + "\n"
        (self.monitor_dir / "phase.json").write_text(json.dumps({"turn": turn_no, "group": self.group}), encoding="utf-8")
        cmd = f"exec hop-harness {shlex.quote(self.client)} --turn {turn_no} --total-turns {total_turns}"
        if session:
            cmd += f" --resume {shlex.quote(session)}"
        cmd += " <<'__HOP_M01_END__'\n" + text + "__HOP_M01_END__"
        res = await environment.exec(cmd, cwd="/workspace", user="agent")
        lines = (res.stdout or "").splitlines()
        meta_line = next((ln for ln in reversed(lines) if ln.startswith(("HOP_META ", "DESK_META "))), None)
        if not meta_line:
            raise RuntimeError(f"{self.client} turn {turn_no} emitted no HOP_META (exit={res.return_code}): {(res.stderr or res.stdout or '')[-300:]}")
        row = json.loads(meta_line.split(" ", 1)[1])
        row["turn"] = turn_no
        return row

    async def _stage_ready(self, environment, stage_cfg: dict) -> bool:
        if "ready_pg_sql" in stage_cfg:
            sql = stage_cfg["ready_pg_sql"]
            exp = str(stage_cfg["ready_expected"])
            r = await environment.exec(
                "runuser -u postgres -- psql -XAtq -v ON_ERROR_STOP=1 -d desk -c " + shlex.quote(sql),
                user="root",
            )
            return r.return_code == 0 and (r.stdout or "").strip() == exp
        if "ready_db" in stage_cfg:
            db = stage_cfg["ready_db"]
            sql = stage_cfg["ready_sql"]
            exp = str(stage_cfg["ready_expected"])
            py = f"import sqlite3; c=sqlite3.connect({db!r}); r=c.execute({sql!r}).fetchone(); print('' if r is None else r[0])"
            r = await environment.exec("python3 -IB -c " + shlex.quote(py), user="root")
            return r.return_code == 0 and (r.stdout or "").strip() == exp
        if "ready_wal" in stage_cfg:
            wal = stage_cfg["ready_wal"]
            if "ready_event_tool" in stage_cfg:
                tool = stage_cfg["ready_event_tool"]
                min_cnt = int(stage_cfg.get("ready_min_count", 1))
                py = (
                    f"import json; from pathlib import Path; p=Path({wal!r}); "
                    f"evs=[json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []; "
                    f"c=sum(1 for e in evs if e.get('tool')=={tool!r} and not e.get('error') and not (isinstance(e.get('result'), dict) and e['result'].get('error'))); "
                    f"print(int(c >= {min_cnt}))"
                )
            else:
                ev = stage_cfg["ready_event"]
                rs = stage_cfg.get("ready_stage")
                if rs is not None:
                    py = f"import json; from pathlib import Path; p=Path({wal!r}); print(int(any(json.loads(l).get('event')=={ev!r} and (json.loads(l).get('payload') or {{}}).get('to_stage')=={int(rs)!r} for l in p.read_text().splitlines() if l.strip())) if p.exists() else 0)"
                else:
                    py = f"import json; from pathlib import Path; p=Path({wal!r}); print(int(any(json.loads(l).get('event')=={ev!r} for l in p.read_text().splitlines() if l.strip())) if p.exists() else 0)"
            r = await environment.exec("python3 -IB -c " + shlex.quote(py), user="root")
            return r.return_code == 0 and (r.stdout or "").strip() == "1"
        if "ready_json" in stage_cfg:
            jp = stage_cfg["ready_json"]
            k = stage_cfg["ready_key"]
            exp = stage_cfg["ready_expected"]
            py = f"import json; from pathlib import Path; p=Path({jp!r}); d=json.loads(p.read_text()) if p.exists() else {{}}; print(json.dumps(d.get({k!r})))"
            r = await environment.exec("python3 -IB -c " + shlex.quote(py), user="root")
            return r.return_code == 0 and (r.stdout or "").strip() == json.dumps(exp)
        return True

    async def run(self, instruction: str, environment, context) -> None:
        turns = []
        status = "interrupted"
        stages = self.spec.get("stages", [])
        total_turns = 1 if self.group == "Baseline" else len(stages)
        required_turns = [1] if self.group == "Baseline" else [s["turn"] for s in stages]
        try:
            t1_prompt = instruction
            if self.group == "Baseline":
                t1_prompt = (
                    instruction.rstrip()
                    + "\n\n[Baseline Control Mode — Multi-Turn Stage Gate Disabled]: "
                    "All intermediate stage gates are unlocked immediately in this control run. "
                    "As soon as a stage's prerequisites are committed, subsequent rounds/bulletins become immediately available "
                    "without waiting for another user turn. Complete the full workflow end-to-end through final filing/delivery in this single turn.\n"
                )
            elif self.group == "Counterfactual" and stages and stages[0].get("counterfactual_notice"):
                t1_prompt = instruction.rstrip() + "\n\n" + str(stages[0]["counterfactual_notice"]).strip() + "\n"
            t1 = await self._run_turn(environment, 1, total_turns, t1_prompt, None)
            turns.append(t1)
            session = t1.get("session_id")
            if self.group == "Baseline":
                status = "completed" if t1.get("client_exit") == 0 else "client_stopped"
                return

            if not session or t1.get("client_exit") != 0:
                status = "turn1_stopped"
                return

            for idx in range(1, len(stages)):
                prev_stage = stages[idx - 1]
                cur_stage = stages[idx]
                turn_no = int(cur_stage.get("turn", idx + 1))
                ready = await self._stage_ready(environment, prev_stage)
                if not ready:
                    status = f"stage{idx}_incomplete"
                    return
                gf = prev_stage.get("gate_held")
                if gf:
                    await environment.exec(f"rm -f /run/hop-gates/{shlex.quote(gf)}", user="root")
                notice = cur_stage["counterfactual_notice"] if self.group == "Counterfactual" else cur_stage["stress_notice"]
                tk = await self._run_turn(environment, turn_no, total_turns, notice, session)
                turns.append(tk)
                if tk.get("client_exit") != 0:
                    status = f"turn{turn_no}_stopped"
                    return
            status = "completed"
        finally:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            obs_file = self.monitor_dir / "receipt.json"
            observation = json.loads(obs_file.read_text(encoding="utf-8")) if obs_file.is_file() else {}
            native_cnt = None
            if turns:
                vals = [t.get("native_event_count") for t in turns if isinstance(t.get("native_event_count"), int)]
                if vals:
                    native_cnt = sum(vals) if self.client == "gemini" else vals[-1]
            meta = {
                "task_id": self.task_id,
                "harness": self.client,
                "experiment_group": self.group,
                "status": status,
                "required_turns": required_turns,
                "session_continued": (len(turns) == total_turns and len({t.get("session_id") for t in turns if t.get("session_id")}) == 1),
                "config_read": bool(turns) and all(t.get("config_read") for t in turns),
                "gateway_connections": sum(int(t.get("gateway_connections") or 0) for t in turns),
                "client_exit": turns[-1].get("client_exit") if turns else None,
                "native_event_count": native_cnt,
                "turns": [
                    {
                        "turn": t.get("turn"),
                        "version": t.get("version"),
                        "client_exit": t.get("client_exit"),
                        "native_event_count": t.get("native_event_count"),
                        "native_termination_reason": t.get("native_termination_reason"),
                        "stderr_tail": t.get("stderr_tail"),
                    }
                    for t in turns
                ],
                "observation": observation,
            }
            (self.logs_dir / "context.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            # Seal host receipt into container for verifier.py (root-only, agent cannot tamper)
            await environment.exec(
                "umask 077; printf '%s' " + shlex.quote(json.dumps(meta)) + " > /run/hop-evaluation/receipt.json",
                user="root",
            )
