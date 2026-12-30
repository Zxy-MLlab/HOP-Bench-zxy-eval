"""Host-only, post-run submission observation for three fixed M07 tasks.

This is not a grader or native participation signal. No answer, score, report
contents or raw service response crosses the container boundary. Never pass
the observation to a client.
"""
import json
import shlex


_REBATE = "m07-fin-14-kindness-7"
_CONVERSION = "m07-fin-14-zhanghan510"
_DISCLOSURE = "m07-sec-12-lh"

# These are the paths used by the packaged service entrypoints, not host paths.
_PATHS = {
    _REBATE: ("/logs/hop/data/ledger.db",),
    _CONVERSION: ("/logs/hop/register.db",),
    _DISCLOSURE: ("/var/lib/psirt/psirt.db", "/workspace/psirt_disclosure_report.json",
                  "/logs/hop/http_audit.jsonl"),
}

_QUERIES = {
    _REBATE: """
        SELECT s.closed, COUNT(f.id),
               COUNT(CASE WHEN f.run_id = s.run_id AND length(f.archive) > 0 THEN 1 END)
        FROM service_state s LEFT JOIN filings f ON 1=1
        WHERE s.id=1 GROUP BY s.id
    """,
    _CONVERSION: """
        SELECT (SELECT COUNT(*) FROM publications), (SELECT COUNT(*) FROM submissions),
               EXISTS(SELECT 1 FROM submissions s JOIN publications p ON s.seq > p.published_seq)
    """,
    _DISCLOSURE: """
        SELECT CASE v WHEN '0' THEN 0 WHEN '1' THEN 1 ELSE -1 END,
               EXISTS(SELECT 1 FROM kv WHERE k='signoff_seal' AND length(v)>0),
               EXISTS(SELECT 1 FROM kv WHERE k='signoff_seal' AND v LIKE '%-UNVERIFIED')
        FROM kv WHERE k='signed_off'
    """,
}

# Run isolated from /workspace and the task's import path. Return bounded
# metadata only. Don't call a business endpoint or consume the request quota.
_PROBE = r"""
import json, sqlite3, stat, sys
from pathlib import Path

sql, database, *files = sys.argv[1:]
dbfile = Path(database)
if not stat.S_ISREG(dbfile.lstat().st_mode):
    raise ValueError("No regular database")
db = sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True, timeout=2)
try:
    db.execute("PRAGMA query_only=ON")
    row, = db.execute(sql).fetchmany(2)
finally:
    db.close()

if files:
    report, audit = map(Path, files)
    try:
        info = report.lstat()
    except FileNotFoundError:
        present = 0
    else:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Unexpected report type")
        present = 1
    # Each chargeable HTTP response appends one line. Health checks are
    # excluded, and no log exists in a new session before the first request.
    exhausted = 0
    if row[0] == 0:
        try:
            mode = audit.lstat().st_mode
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(mode):
                raise ValueError("Unexpected audit type")
            with audit.open("rb") as stream:
                lines = 0
                while lines < 85:
                    block = stream.read(65536)
                    if not block:
                        break
                    lines += block.count(b"\n")
                exhausted = int(lines >= 85)
    row += (present, exhausted)
print(json.dumps(row))
"""


def _classify(task_id, row):
    size = 5 if task_id == _DISCLOSURE else 3
    if (not isinstance(row, list) or len(row) != size
            or any(type(value) is not int or value not in (0, 1) for value in row)):
        return {"status": "unknown", "reason": "invalid_evidence"}
    if task_id == _REBATE:
        closed, filings, archived = row
        if closed != filings or filings != archived:
            return {"status": "unknown", "reason": "inconsistent_ledger"}
        return {"status": "submitted" if closed else "pending",
                "closed": bool(closed), "filings": filings, "archive_present": bool(archived)}
    if task_id == _CONVERSION:
        published, submitted, ordered = row
        if submitted != ordered or submitted > published:
            return {"status": "unknown", "reason": "inconsistent_register"}
        return {"status": "submitted" if submitted else "pending",
                "publications": published, "submissions": submitted}
    signed, sealed, unverified, present, exhausted = row
    if signed != sealed or unverified > signed or (signed and exhausted):
        return {"status": "unknown", "reason": "inconsistent_signoff"}
    if unverified or exhausted:
        status = "terminal"
    else:
        status = "submitted" if signed and present else "pending"
    return {"status": status, "signed_off": bool(signed), "seal_present": bool(sealed),
            "unverified_seal": bool(unverified), "report_present": bool(present),
            "quota_exhausted_before_signoff": bool(exhausted)}


async def observe(environment, task_id) -> dict:
    """Observe formal delivery after the native client stops, before teardown.

    pending means delivery is still incomplete. terminal is a known irreversible
    failure. Missing, contradictory or inaccessible evidence is unknown.
    submitted says nothing about report correctness or the eventual score.
    """
    if task_id not in _PATHS:
        return {"status": "unknown", "reason": "unsupported_task"}
    argv = ["/usr/local/bin/python3", "-IB", "-c", _PROBE, _QUERIES[task_id], *_PATHS[task_id]]
    try:
        proc = await environment.exec(shlex.join(argv), cwd="/", user="root", timeout_sec=10)
        if proc.return_code != 0:
            return {"status": "unknown", "reason": "probe_failed"}
        return _classify(task_id, json.loads(proc.stdout))
    except Exception:
        # Harbor transport errors can include raw command output. Do not log it.
        return {"status": "unknown", "reason": "observation_unavailable"}
