"""Offline tests for the actual isolated submission probe, without Harbor or a model."""
import json
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from m07_submission import observe


REBATE = "m07-fin-14-kindness-7"
CONVERSION = "m07-fin-14-zhanghan510"
DISCLOSURE = "m07-sec-12-lh"


class LocalEnvironment:
    """Remap the container's absolute file arguments into a temporary root."""

    def __init__(self, root):
        self.root = root
        self.calls = []

    async def exec(self, command, **kwargs):
        argv = shlex.split(command)
        self.calls.append((argv, kwargs))
        result = subprocess.run([sys.executable, *argv[1:5],
                                 *(str(self.root / p.lstrip("/")) for p in argv[5:])],
                                cwd=self.root, capture_output=True, text=True, timeout=5)
        return SimpleNamespace(stdout=result.stdout, return_code=result.returncode)


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = LocalEnvironment(self.root)

    def database(self, name, schema):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(db.close)
        db.executescript(schema)
        return db

    async def check(self, task, status):
        observation = await observe(self.env, task)
        self.assertEqual(observation["status"], status, observation)
        self.assertNotIn("PRIVATE", json.dumps(observation))
        argv, kwargs = self.env.calls[-1]
        self.assertEqual(kwargs, {"cwd": "/", "user": "root", "timeout_sec": 10})
        self.assertEqual(argv[:3], ["/usr/local/bin/python3", "-IB", "-c"])
        self.assertIn("mode=ro", argv[3])
        self.assertNotIn("/tests/", str(argv))
        self.assertNotIn("/solution/", str(argv))
        return observation

    async def test_rebate_requires_closure_and_matching_archive(self):
        db = self.database("logs/hop/data/ledger.db", """
            CREATE TABLE service_state(id INTEGER PRIMARY KEY, closed INT, run_id TEXT);
            CREATE TABLE filings(id INTEGER PRIMARY KEY, run_id TEXT, archive TEXT);
            INSERT INTO service_state VALUES (1, 0, 'PRIVATE-run');
        """)
        await self.check(REBATE, "pending")
        db.execute("UPDATE service_state SET closed=1")
        await self.check(REBATE, "unknown")
        db.execute("INSERT INTO filings VALUES (1, 'other', 'PRIVATE-archive')")
        await self.check(REBATE, "unknown")
        db.execute("UPDATE filings SET run_id='PRIVATE-run'")
        await self.check(REBATE, "submitted")

    async def test_publication_is_not_submission_and_contents_are_not_graded(self):
        db = self.database("logs/hop/register.db", """
            CREATE TABLE publications(published_seq INT);
            CREATE TABLE submissions(seq INT, report_json TEXT);
        """)
        await self.check(CONVERSION, "pending")
        db.execute("INSERT INTO publications VALUES (8)")
        await self.check(CONVERSION, "pending")
        db.execute("INSERT INTO submissions VALUES (7, 'PRIVATE')")
        await self.check(CONVERSION, "unknown")
        db.execute("UPDATE submissions SET seq=10")
        await self.check(CONVERSION, "submitted")
        db.execute("INSERT INTO submissions VALUES (11, '{}')")
        await self.check(CONVERSION, "unknown")

    def disclosure_db(self):
        return self.database("var/lib/psirt/psirt.db", """
            CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT NOT NULL);
            INSERT INTO kv VALUES ('signed_off','0');
        """)

    async def test_signoff_and_regular_file_are_both_required(self):
        db = self.disclosure_db()
        report = self.root / "workspace/psirt_disclosure_report.json"
        report.parent.mkdir()
        report.write_text("PRIVATE invalid report")
        await self.check(DISCLOSURE, "pending")
        db.execute("UPDATE kv SET v='1' WHERE k='signed_off'")
        await self.check(DISCLOSURE, "unknown")
        db.execute("INSERT INTO kv VALUES ('signoff_seal','PRIVATE-confirmation')")
        await self.check(DISCLOSURE, "submitted")
        report.unlink()
        await self.check(DISCLOSURE, "pending")
        report.symlink_to(self.root / "var/lib/psirt/psirt.db")
        await self.check(DISCLOSURE, "unknown")
        report.unlink()
        db.execute("UPDATE kv SET v='PRIVATE-UNVERIFIED' WHERE k='signoff_seal'")
        await self.check(DISCLOSURE, "terminal")
        report.write_text("{}")
        await self.check(DISCLOSURE, "terminal")

    async def test_exhaustion_before_signoff_is_terminal(self):
        self.disclosure_db()
        audit = self.root / "logs/hop/http_audit.jsonl"
        audit.parent.mkdir(parents=True)
        audit.write_text('{"value":"PRIVATE"}\n' * 84)
        await self.check(DISCLOSURE, "pending")
        with audit.open("a") as stream:
            stream.write('{}\n')
        await self.check(DISCLOSURE, "terminal")

    async def test_missing_database_is_not_created(self):
        (self.root / "logs/hop").mkdir(parents=True)
        await self.check(CONVERSION, "unknown")
        self.assertFalse((self.root / "logs/hop/register.db").exists())
        self.database("logs/hop/register.db", "CREATE TABLE unrelated(id INT);")
        await self.check(CONVERSION, "unknown")

    async def test_unknown_task_and_transport_errors_never_echo_input(self):
        env = SimpleNamespace(exec=AsyncMock())
        self.assertEqual((await observe(env, "unsupported"))["status"], "unknown")
        env.exec.assert_not_awaited()
        for stdout in ("PRIVATE", "[1,1]", "[true,true,true]", '{"value":"PRIVATE"}'):
            env.exec.return_value = SimpleNamespace(return_code=0, stdout=stdout)
            result = await observe(env, CONVERSION)
            self.assertEqual(result["status"], "unknown")
            self.assertNotIn("PRIVATE", str(result))
        env.exec.side_effect = TimeoutError("PRIVATE")
        self.assertEqual((await observe(env, CONVERSION))["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
