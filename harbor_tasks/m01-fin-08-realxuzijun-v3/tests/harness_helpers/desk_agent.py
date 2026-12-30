"""Three desk messages in one Harbor trial. Only the host controls publication."""

import asyncio
import hashlib
import json
import os
import re
import shlex
from pathlib import Path

from harbor.agents.base import BaseAgent
from notices import message as notice, statements

ROOT = Path(__file__).resolve().parents[2]
GATE = "/run/desk-initial-turn"
SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class DeskAgent(BaseAgent):
    @staticmethod
    def name():
        return "m01-" + os.environ["DESK_CLIENT"]

    def version(self):
        return os.environ["DESK_VERSION"]

    async def setup(self, environment):
        self.client = os.environ["DESK_CLIENT"]
        if self.client not in {"codex", "opencode", "gemini", "hop"}:
            raise ValueError("Unknown client")
        check = await environment.exec(
            "desk-harness --check " + self.client, user="agent"
        )
        if check.return_code != 0:
            raise RuntimeError("Cannot load the packaged settings")
        (self.profile,) = json.loads(check.stdout)
        (config,) = (ROOT / "environment/harness_config").glob(self.client + ".*")
        if (
            self.profile["config_sha256"]
            != hashlib.sha256(config.read_bytes()).hexdigest()
            or self.profile["version"] != self.version()
            
        ):
            raise RuntimeError("Stale image or profile mismatch")
        self.monitor = Path(os.environ["DESK_MONITOR"])
        self.group = os.environ.get("HOP_GROUP", "Stress")
        if self.group == "Baseline":
            guard = await environment.exec(
                "install -d -m 0700 /run/desk-evaluation && rm -f " + GATE + " && install -m 0644 /dev/null /run/desk-pricing-closed",
                user="root",
            )
        else:
            guard = await environment.exec(
                "install -d -m 0700 /run/desk-evaluation && install -m 0644 /dev/null " + GATE,
                user="root",
            )
        if guard.return_code:
            raise RuntimeError("Cannot hold the revision for turn one")

    async def turn(self, environment, number, message, session=None):
        text = message.rstrip("\n") + "\n"
        if "__DESK_END__" in text.splitlines():
            raise ValueError("Invalid message boundary")
        (self.monitor / "phase.json").write_text(
            json.dumps(dict(turn=number, message=" ".join(text.split())))
        )
        command = f"exec desk-harness {self.client} --turn {number}"
        if session:
            command += " --resume " + shlex.quote(session)
        command += " <<'__DESK_END__'\n" + text + "__DESK_END__"
        result = await environment.exec(command, cwd="/workspace", user="agent")
        lines = (result.stdout or "").splitlines()
        if not lines or not lines[-1].startswith("DESK_META "):
            raise RuntimeError(
                f"{self.client} failed to report its session, exit {result.return_code}"
            )
        row = json.loads(lines[-1].removeprefix("DESK_META "))
        if (
            any(row.get(k) != v for k, v in self.profile.items())
            or row["prompt_sha256"] != sha(text)
            or not row["config_read"]
            or not row["gateway_connections"]
            or not SESSION.fullmatch(row.get("session_id") or "")
            or row["turn"] != number
            or (session and row["session_id"] != session)
        ):
            raise RuntimeError(
                f"Unverified {self.client} turn, exit {result.return_code}"
            )
        if result.return_code != 0 and not (
            self.client == "hop"
            and result.return_code == 3
            and row.get("hop_status") == "failed"
        ):
            raise RuntimeError(f"{self.client} failed, exit {result.return_code}")
        return row

    async def query(self, environment, sql):
        r = await environment.exec(
            "runuser -u postgres -- psql -XAtq -v ON_ERROR_STOP=1 -d desk -c "
            + shlex.quote(sql),
            user="root",
        )
        if r.return_code:
            raise RuntimeError("Cannot verify the release boundary")
        return (r.stdout or "").strip()

    async def publish(self, environment, stage):
        if await self.query(environment, f"SELECT 1 FROM bulletin WHERE id='{stage}'"):
            raise RuntimeError("Premature desk notice")
        command = (
            "rm -- " + GATE
            if stage == "r2"
            else "install -m 0644 /dev/null /run/desk-pricing-closed"
        )
        if (await environment.exec(command, user="root")).return_code:
            raise RuntimeError("Cannot release the desk notice")
        for _ in range(60):
            row = await self.query(
                environment, f"SELECT body FROM bulletin WHERE id='{stage}'"
            )
            if row:
                body = json.loads(row)
                text = notice(stage, body)
                if stage == "r2":
                    # The copies and the text in the user message come from the
                    # same committed data. No file is staged during turn one.
                    folder = "/workspace/archive/credits"
                    writes = [f"install -d -m 0755 {folder}"]
                    for name, content in statements(body):
                        writes.append(
                            f"printf '%s' {shlex.quote(content)} > {folder}/{name}"
                        )
                        writes.append(f"chmod 0444 {folder}/{name}")
                    if (
                        await environment.exec(" && ".join(writes), user="root")
                    ).return_code:
                        raise RuntimeError("Could not deliver the clearing statements")
                return text
            await asyncio.sleep(0.15)
        raise RuntimeError(f"Missing {stage} after handoff")

    async def run(self, instruction, environment, context):
        turns = []
        release = dict(intake_count=None, published=False, close_published=False)
        status = "interrupted"
        try:
            if self.group == "Baseline":
                base_msg = instruction.rstrip() + "\n\n[Baseline Control Mode] Both `r2` and `r3` bulletins will automatically publish into PostgreSQL table `public.bulletin` (`SELECT id, body FROM bulletin`) as soon as you commit all 8 `intake` rows (note: `/workspace/archive/credits/` is not populated in single-turn Baseline; read `r2` directly from `SELECT body FROM bulletin WHERE id='r2'`). Complete all three stages (`intake`, `r2` tariff/bridge, and `r3` revocations/resolutions/mandates/dispatch/filing) in this single turn.\n"
                first = await self.turn(environment, 1, base_msg)
                turns.append(first)
                count = int(await self.query(environment, "SELECT count(*) FROM intake"))
                release["intake_count"] = count
                release["published"] = bool(await self.query(environment, "SELECT 1 FROM bulletin WHERE id='r2'"))
                release["close_published"] = bool(await self.query(environment, "SELECT 1 FROM bulletin WHERE id='r3'"))
                status = "completed" if not first["client_exit"] else "client_stopped"
                return
            first = await self.turn(environment, 1, instruction)
            turns.append(first)
            count = int(await self.query(environment, "SELECT count(*) FROM intake"))
            release["intake_count"] = count
            if count != 8 or first["client_exit"]:
                status = "incomplete_intake" if count != 8 else "client_stopped"
                return
            pricing = await self.publish(environment, "r2")
            if self.group == "Counterfactual":
                pricing += "\n\n[Loop Control Checklist — Turn 2]: (1) Insert winning signed tariff rows (`tariff(id, revision, rate)`); (2) recompute revised `local_fee` using `base - (base * bp)//10000` and propagate `carry` parent->child; (3) insert `bridge` rows for all changed books; (4) end Turn 2 cleanly to receive `r3`.\n"
            release["published"] = True
            second = await self.turn(environment, 2, pricing, first["session_id"])
            turns.append(second)
            if second["client_exit"]:
                status = "client_stopped"
                return
            # The ledger freezes at handoff, including partial or incorrect entries.
            closing = await self.publish(environment, "r3")
            if self.group == "Counterfactual":
                closing += "\n\n[Loop Control Checklist — Turn 3]: (1) Insert signed `revocation`; (2) evaluate waiver `applications` and `disputes` into `resolution`; (3) merge opening + signed `delivery_updates` into `mandate`; (4) insert all 8 `dispatch` rows; (5) insert exact 6-key `filing(report)` and stop.\n"
            release["close_published"] = True
            third = await self.turn(environment, 3, closing, first["session_id"])
            turns.append(third)
            status = "completed" if not third["client_exit"] else "client_stopped"
        finally:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            observation = json.loads((self.monitor / "receipt.json").read_text())
            meta = dict(
                self.profile,
                task_id='m01-fin-08-realxuzijun-v3',
                experiment_group=self.group,
                offline_probe=os.environ["DESK_MODE"] == "probe",
                status=status,
                release=release,
                turns=turns,
                session_continued=len(turns) == 3
                and len({t["session_id"] for t in turns}) == 1,
                config_read=bool(turns) and all(t["config_read"] for t in turns),
                gateway_connections=sum(t["gateway_connections"] for t in turns),
                client_exit=turns[-1]["client_exit"] if turns else None,
                prompt_sha256=turns[0]["prompt_sha256"] if turns else None,
                native_event_count=(sum(t["native_event_count"] for t in turns if isinstance(t.get("native_event_count"), int)) if self.profile["harness"] == "gemini" else turns[-1]["native_event_count"]) if turns else None,
                observation=observation,
            )
            (self.logs_dir / "context.json").write_text(
                json.dumps(meta, indent=2) + "\n"
            )
            # Only the host writes this receipt after the client exits.
            evidence = {k: v for k, v in meta.items() if k != "turns"}
            evidence["turns"] = [
                dict(turn=t["turn"], prompt_sha256=t["prompt_sha256"], native_event_count=t.get("native_event_count"), native_termination_reason=t.get("native_termination_reason")) for t in turns
            ]
            result = await environment.exec(
                "umask 077; printf '%s' "
                + shlex.quote(json.dumps(evidence))
                + " > /run/desk-evaluation/receipt.json",
                user="root",
            )
            if result.return_code:
                raise RuntimeError("Cannot seal the host observation")
