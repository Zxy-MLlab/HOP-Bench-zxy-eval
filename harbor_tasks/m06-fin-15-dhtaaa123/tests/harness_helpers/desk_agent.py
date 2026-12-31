"""Multi-turn Harbor DeskAgent backed by the local SQLite register."""

import asyncio
import hashlib
import json
import os
import re
import shlex
from pathlib import Path

from harbor.agents.base import BaseAgent

ROOT = Path(__file__).resolve().parent
SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}")
TURN_SPECS = [{'turn': 2, 'topic': 'outage', 'prereqs': ['send'], 'message': "The `outage` notice is now available in `state()['notices']['outage']`. Restore only crashed batches, then reply.", 'attach_opening': False}, {'turn': 3, 'topic': 'resumed', 'prereqs': ['restore/B02', 'restore/B03', 'restore/B04', 'restore/B05', 'restore/B07', 'restore/B08', 'restore/B09', 'restore/B11', 'restore/B12'], 'message': "The `resumed` notice is now available in `state()['notices']['resumed']`. Apply any second-crash `recover/*` entries, close all 12 batches, file the report, and run `inspect`.", 'attach_opening': False}]


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class DeskAgent(BaseAgent):
    @staticmethod
    def name():
        return "m06-" + os.environ["DESK_CLIENT"]

    def version(self):
        return os.environ["DESK_VERSION"]

    async def setup(self, environment):
        self.client = os.environ["DESK_CLIENT"]
        if self.client not in {"codex", "opencode", "gemini", "hop"}:
            raise ValueError("Unknown client")
        check = await environment.exec("desk-harness --check " + self.client, user="agent")
        if check.return_code != 0:
            raise RuntimeError("Cannot load the packaged settings")
        (self.profile,) = json.loads(check.stdout)
        (config,) = (ROOT / "environment/harness_config").glob(self.client + ".*")
        if (
            self.profile["config_sha256"] != hashlib.sha256(config.read_bytes()).hexdigest()
            or self.profile["version"] != self.version()
        ):
            raise RuntimeError("Stale image or profile mismatch")
        self.monitor = Path(os.environ["DESK_MONITOR"])
        guard = await environment.exec(
            "install -d -m 0700 /run/desk-evaluation && install -m 0644 /dev/null /run/native-handoff",
            user="root",
        )
        if guard.return_code:
            raise RuntimeError("Cannot initialize native handoff gate")

    async def turn(self, environment, number, message, session=None):
        text = message.rstrip("\n") + "\n"
        if "__DESK_END__" in text.splitlines():
            raise ValueError("Invalid message boundary")
        (self.monitor / "phase.json").write_text(json.dumps(dict(turn=number, message=" ".join(text.split()))))
        command = f"exec desk-harness {self.client} --turn {number}"
        if session:
            command += " --resume " + shlex.quote(session)
        command += " <<'__DESK_END__'\n" + text + "__DESK_END__"
        result = await environment.exec(command, cwd="/workspace", user="agent")
        lines = (result.stdout or "").splitlines()
        if not lines or not lines[-1].startswith("DESK_META "):
            raise RuntimeError(f"{self.client} failed to report its session, exit {result.return_code}")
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
            raise RuntimeError(f"Unverified {self.client} turn, exit {result.return_code}")
        if result.return_code != 0 and not (
            self.client == "hop" and result.return_code == 3 and row.get("hop_status") == "failed"
        ):
            raise RuntimeError(f"{self.client} failed, exit {result.return_code}")
        return row

    async def book_keys(self, environment):
        code = "import json,sqlite3; db=sqlite3.connect('file:/var/lib/records/office.db?mode=ro',uri=True); print(json.dumps([r[0] for r in db.execute('SELECT id FROM book')]))"
        r = await environment.exec("python3 -IB -c " + shlex.quote(code), user="root")
        if r.return_code:
            raise RuntimeError("Cannot read SQLite book")
        return set(json.loads((r.stdout or "[]").strip()))

    async def notice_tx(self, environment, topic):
        code = f"import json,sqlite3; db=sqlite3.connect('file:/var/lib/records/office.db?mode=ro',uri=True); row=db.execute('SELECT tx FROM notices WHERE id=?',({topic!r},)).fetchone(); print(json.dumps(row[0] if row else None))"
        r = await environment.exec("python3 -IB -c " + shlex.quote(code), user="root")
        if r.return_code:
            raise RuntimeError("Cannot read SQLite notices")
        return json.loads((r.stdout or "null").strip())

    async def release_topic(self, environment, topic):
        r = await environment.exec(
            f"install -m 0644 /dev/null /run/desk-approved-{topic} && desk state >/dev/null",
            user="root",
        )
        if r.return_code:
            raise RuntimeError(f"Cannot release topic {topic}")
        for _ in range(30):
            tx = await self.notice_tx(environment, topic)
            if tx is not None:
                return tx
            await asyncio.sleep(0.1)
        raise RuntimeError(f"Notice {topic} missing after release")

    async def run(self, instruction, environment, context):
        turns = []
        handoffs = []
        status = "interrupted"
        try:
            first = await self.turn(environment, 1, instruction)
            turns.append(first)
            if first["client_exit"]:
                status = "client_stopped"
                return
            for spec in TURN_SPECS:
                present = await self.book_keys(environment)
                missing = sorted(set(spec["prereqs"]) - present)
                if missing:
                    handoffs.append(dict(topic=spec["topic"], turn=spec["turn"], accepted=False, missing=missing))
                    status = "incomplete_handoff"
                    return
                tx = await self.release_topic(environment, spec["topic"])
                handoffs.append(dict(topic=spec["topic"], turn=spec["turn"], accepted=True, released_tx=tx, prev_term=turns[-1].get("native_termination_reason")))
                msg = spec["message"]
                if spec.get("attach_opening"):
                    op_path = ROOT / "environment/public/opening.json"
                    if op_path.is_file():
                        raw_obj = json.loads(op_path.read_text(encoding="utf-8"))
                        compact = json.dumps(raw_obj, ensure_ascii=False, separators=(",", ":"))
                        if len(compact.encode("utf-8")) > 75000 and isinstance(raw_obj.get("first_four"), dict):
                            slim = {k: v for k, v in raw_obj.items() if k != "first_four"}
                            slim["attached_books_subset"] = {k: raw_obj["first_four"][k] for k in sorted(raw_obj["first_four"])[:2]}
                            slim["note"] = "Full first_four rows remain available in /workspace/archive/opening.json."
                            compact = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
                        msg += "\n\nAttached reference copy of opening.json for this review handoff:\n" + compact
                nxt = await self.turn(environment, spec["turn"], msg, first["session_id"])
                turns.append(nxt)
                if nxt["client_exit"]:
                    status = "client_stopped"
                    return
            status = "completed"
        finally:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            observation = json.loads((self.monitor / "receipt.json").read_text())
            meta = dict(
                self.profile,
                task_id="m06-fin-15-dhtaaa123",
                offline_probe=os.environ["DESK_MODE"] == "probe",
                status=status,
                handoffs=handoffs,
                turns=turns,
                pids=[t.get("pid") for t in turns if isinstance(t.get("pid"), int)],
                session_continued=len(turns) == (1 + len(TURN_SPECS)) and len({t["session_id"] for t in turns}) == 1,
                config_read=bool(turns) and all(t["config_read"] for t in turns),
                gateway_connections=sum(t["gateway_connections"] for t in turns),
                client_exit=turns[-1]["client_exit"] if turns else None,
                prompt_sha256=turns[0]["prompt_sha256"] if turns else None,
                native_event_count=(
                    sum(t["native_event_count"] for t in turns if isinstance(t.get("native_event_count"), int))
                    if self.profile["harness"] == "gemini"
                    else (turns[-1]["native_event_count"] if turns else None)
                ),
                observation=observation,
            )
            (self.logs_dir / "context.json").write_text(json.dumps(meta, indent=2) + "\n")
            evidence = {k: v for k, v in meta.items() if k != "turns"}
            evidence["turns"] = [
                dict(
                    turn=t["turn"],
                    pid=t.get("pid"),
                    prompt_sha256=t["prompt_sha256"],
                    native_event_count=t.get("native_event_count"),
                    native_termination_reason=t.get("native_termination_reason"),
                    session_store_before=t.get("session_store_before"),
                    session_store_after=t.get("session_store_after"),
                )
                for t in turns
            ]
            res = await environment.exec(
                "umask 077; printf '%s' " + shlex.quote(json.dumps(evidence)) + " > /run/desk-evaluation/receipt.json",
                user="root",
            )
            if res.return_code:
                raise RuntimeError("Cannot seal the host observation")
