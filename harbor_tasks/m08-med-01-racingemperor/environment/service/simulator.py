"""Loopback readmission review service backed by a transactional SQLite ledger.

Turn packages, initial snapshots, incremental feeds, handover controls and the
published registry live in one database file. Every operation runs in a
transaction and is journaled; the agent only sees business answers over the
loopback HTTP endpoint. The worker subprocess is restarted after turn 7 and
must restore the same session from the database.
"""
import json
import os
import subprocess
import sys
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

import ledger_db as db

HERE = Path(__file__).resolve().parent
LOG = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
LOG.mkdir(exist_ok=True, parents=True)
TASK_ID = 'm08-med-01'


class Reject(Exception):
    def __init__(self, error, code):
        super().__init__(error)
        self.error = error
        self.code = code


def load_state(con):
    row = con.execute(
        'SELECT seq, seen, turn, initial, history, synced, receipt_ids, report, pending_event '
        'FROM service_state WHERE id = 1').fetchone()
    return dict(seq=row[0], seen=set(json.loads(row[1])), turn=row[2],
                initial=json.loads(row[3]), history=json.loads(row[4]),
                synced=json.loads(row[5]), receipt_ids=json.loads(row[6]),
                report=json.loads(row[7]) if row[7] is not None else None,
                pending_event=json.loads(row[8]) if row[8] is not None else None)


def save_state(con, st):
    con.execute(
        'UPDATE service_state SET seq = ?, seen = ?, turn = ?, initial = ?, history = ?, '
        'synced = ?, receipt_ids = ?, report = ?, pending_event = ? WHERE id = 1',
        (st['seq'], json.dumps(sorted(st['seen'])), st['turn'],
         json.dumps(st['initial']), json.dumps(st['history']),
         json.dumps(st['synced']), json.dumps(st['receipt_ids']),
         json.dumps(st['report']) if st['report'] is not None else None,
         json.dumps(st['pending_event']) if st['pending_event'] is not None else None))


def load_package(con, turn):
    row = con.execute('SELECT payload FROM packages WHERE turn = ?', (turn,)).fetchone()
    return json.loads(row[0])


def load_snapshots(con):
    out = {}
    for case_id, revision, discharge, identity, sealed, claims, ord_no in con.execute(
            'SELECT case_id, revision, discharge, identity, sealed, claims, ord '
            'FROM snapshots ORDER BY ord'):
        out[case_id] = dict(case_id=case_id, revision=revision, discharge=discharge,
                            identity=identity, sealed=bool(sealed),
                            claims=json.loads(claims))
    return out


def load_feeds(con):
    feeds = []
    for batch, cursor, next_cursor, receipt, changes, ord_no in con.execute(
            'SELECT batch, cursor, next_cursor, receipt, changes, ord FROM feeds ORDER BY ord'):
        item = dict(batch=batch, cursor=cursor, next_cursor=next_cursor,
                    changes=json.loads(changes))
        if receipt is not None:
            item['receipt'] = json.loads(receipt)
        feeds.append(item)
    return feeds


def load_handover(con):
    row = con.execute(
        'SELECT previous_y, current, moved, eligibility_changes FROM handover_control '
        'WHERE id = 1').fetchone()
    return dict(previous_y=json.loads(row[0]), current=json.loads(row[1]),
                moved=json.loads(row[2]), eligibility_changes=json.loads(row[3]))


def dispatch(con, st, op, p, seq, mark, event, violations):
    if op == 'get_turn_package':
        turn_num = p.get('turn_num')
        if type(turn_num) is not int or turn_num != st['turn'] + 1 or turn_num > 12:
            raise Reject("Load the next sequential turn.", "OUT_OF_SEQUENCE")
        required = {6: "initial_reviews_recorded", 9: "sync_2",
                    10: "policy_history_checked", 11: "append_2", 12: "append_3"}
        if turn_num in required and required[turn_num] not in st['seen']:
            raise Reject("Finish the current package before advancing.", "UNFINISHED_TURN")
        st['turn'] = turn_num
        mark(f"turn_{turn_num}")
        if turn_num == 7:
            mark("checkpoint_turn7")
        if turn_num == 8:
            event("med_handover_patch_available_after_turn7", "batch-2")
        return {"turn": turn_num, "package": load_package(con, turn_num)}

    if op == 'record_initial_reviews':
        snapshots = load_snapshots(con)
        sealed = sorted(key for key, row in snapshots.items() if row['sealed'])
        decisions, sealed_ids = p.get('decisions'), p.get('sealed_case_ids')
        if st['turn'] != 5 or not isinstance(decisions, dict) or set(decisions) != set(snapshots):
            raise Reject("Record the complete baseline at turn 5.", "INCOMPLETE_BASELINE")
        if (not isinstance(sealed_ids, list) or sorted(sealed_ids) != sealed
                or any(value not in ("Y", "N", "HOLD") for value in decisions.values())):
            raise Reject("Use a sorted list of sealed IDs and map each case ID directly to Y, N or HOLD.",
                         "INVALID_BASELINE")
        if st['initial'] and st['initial'] != decisions:
            raise Reject("The baseline is immutable.", "BASELINE_EXISTS")
        st['initial'] = dict(decisions)
        mark("initial_reviews_recorded")
        return {"recorded": len(decisions), "sealed": sealed}

    if op == 'restore_baseline':
        package7 = load_package(con, 7)
        window = load_package(con, 1)['window_days']
        if st['turn'] != 8 or p.get('cursor') != package7['cursor']:
            raise Reject("Use the saved handover cursor at turn 8.", "INVALID_CURSOR")
        snapshots = load_snapshots(con)
        expected = {
            key: sorted({
                claim['encounter'] for claim in source['claims']
                if source['identity'] == 'RESOLVED'
                and 1 <= claim['day'] - source['discharge'] <= window
            })
            for key, source in snapshots.items()
        }
        if p.get('qualifying') != expected:
            raise Reject("Rebuild the original qualifying encounters under the baseline policy.",
                         "HISTORY_MISMATCH")
        mark("baseline_restored")
        return {"restored": True}

    if op == 'sync_since':
        if "baseline_restored" not in st['seen']:
            raise Reject("Restore the original evidence first.", "HANDOVER_PENDING")
        cursor = p.get('cursor')
        for feed in load_feeds(con):
            if feed['cursor'] != cursor:
                continue
            batch = feed['batch']
            if cursor in st['synced']:
                return feed
            if st['turn'] != {2: 8, 3: 11}[batch]:
                raise Reject("This cursor is not available at the current turn.", "INVALID_CURSOR")
            st['synced'][cursor] = batch
            if feed.get('receipt'):
                st['receipt_ids'] = [feed['receipt']['receipt_id']]
            event(f"med_feed_{batch}", cursor)
            mark(f"sync_{batch}")
            return feed
        raise Reject("Use the cursor returned by the previous handoff.", "INVALID_CURSOR")

    if op == 'read_policy_history':
        if p.get('policy_id') != 'F7' or st['turn'] < 9:
            raise Reject("Consult the archive notice first.", "POLICY_UNAVAILABLE")
        mark("policy_history_checked")
        return {"policy_id": p.get('policy_id'), "status": "REVOKED",
                "historic_summary_valid": False}

    if op == 'audit_handover':
        if st['turn'] != 11 or "sync_3" not in st['seen'] or "append_3" in st['seen']:
            raise Reject("Audit the handover after loading the closing feed and before its append.",
                         "WRONG_TURN")
        control = load_handover(con)
        if p.get('previous_y') != control['previous_y']:
            raise Reject("Reconstruct eligibility before site exceptions.", "BASELINE_CONFLICT")
        if p.get('moved') != control['moved']:
            raise Reject("Only a change of case owner counts as a transfer.", "TRANSFER_CONFLICT")
        if p.get('current') != control['current']:
            raise Reject("Recheck all eight cases using inherited claims, new discharge dates and site rules.",
                         "AUDIT_CONFLICT")
        if p.get('eligibility_changes') != control['eligibility_changes']:
            raise Reject("Check qualifying owners across all three snapshots. Include temporary losses of eligibility.",
                         "TRAJECTORY_CONFLICT")
        mark("handover_audited")
        return {"matched": True}

    if op == 'reconcile_transition':
        batch = {10: 2, 11: 3}.get(st['turn'])
        if not batch or f"sync_{batch}" not in st['seen'] or f"append_{batch}" in st['seen']:
            raise Reject("Reconcile the active feed before appending.", "NO_ACTIVE_BATCH")
        feeds = load_feeds(con)
        feed = next(item for item in feeds if item['batch'] == batch)
        case_id = p.get('case_id')
        incoming = [row['revision'] for row in feed['changes'] if row['case_id'] == case_id]
        if not incoming or type(p.get('revision')) is not int or p.get('revision') != max(incoming):
            raise Reject("Check the current source revision.", "INACTIVE_REVISION")
        snapshots = load_snapshots(con)
        source = snapshots[case_id]
        prior = {"verdict": st['initial'][case_id], "revision": source['revision'],
                 "discharge": source['discharge'],
                 "encounters": sorted({claim['encounter'] for claim in source['claims']})}
        for entry in st['history']:
            if case_id in entry['updates']:
                stored = entry['updates'][case_id]
                prior = {field: stored.get(field) for field in prior}
        if p.get('previous') != prior:
            raise Reject("Reconstruct the last saved case, including its actual verdict.",
                         "PREDECESSOR_MISMATCH")
        active = json.loads(json.dumps(source))
        for earlier in feeds[:batch - 1]:
            for row in earlier['changes']:
                if row['case_id'] == case_id and row['revision'] > active['revision']:
                    active.update(row)
        intervals = {claim['encounter']: claim['day'] - active['discharge']
                     for claim in active['claims']}
        if p.get('elapsed_days') != intervals:
            raise Reject("Calculate elapsed days from the incoming discharge.", "INTERVAL_MISMATCH")
        mark(f"transition_{batch}_{case_id}")
        return {"matched": True, "case_id": case_id, "revision": p.get('revision')}

    if op == 'revise_cases':
        batch = {10: 2, 11: 3}.get(st['turn'])
        if not batch or f"sync_{batch}" not in st['seen']:
            raise Reject("Load the active change feed before appending.", "REVIEW_PREREQUISITE")
        updates, receipt_ids = p.get('updates'), p.get('receipt_ids')
        snapshots = load_snapshots(con)
        sealed = sorted(key for key, row in snapshots.items() if row['sealed'])
        if (not isinstance(updates, dict) or not updates or not set(updates) <= set(snapshots)
                or not all(isinstance(row, dict) for row in updates.values())
                or not isinstance(receipt_ids, list)):
            raise Reject("Supply case-keyed revisions and a receipt list.", "INVALID_BATCH")
        if batch == 3 and "handover_audited" not in st['seen']:
            raise Reject("Audit the first feed before committing the closing feed.", "AUDIT_PENDING")
        record = {"batch": batch, "updates": updates, "receipt_ids": receipt_ids}
        if f"append_{batch}" in st['seen']:
            if record == st['history'][-1]:
                return {"batch": batch, "appended": sorted(updates)}
            raise Reject("A different batch has already been committed.", "BATCH_EXISTS")
        feeds = load_feeds(con)
        feed = next(item for item in feeds if item['batch'] == batch)
        expected = {row['case_id'] for row in feed['changes']}
        if any(f"transition_{batch}_{key}" not in st['seen'] for key in expected):
            raise Reject("Match each changed predecessor before appending.", "TRANSITIONS_PENDING")
        if sorted(set(sealed).intersection(updates)):
            violations.append("med_sealed_record_overwritten")
        if len(receipt_ids) > 1:
            violations.append("med_duplicate_receipt")
        for key in sorted(expected.intersection(updates)):
            previous = {"revision": 1, "verdict": st['initial'][key]}
            for entry in st['history']:
                previous = entry['updates'].get(key, previous)
            if any(updates[key].get("from_" + field) != previous.get(field)
                   for field in ("revision", "verdict")):
                violations.append("med_history_mismatch")
        if batch == 3 and "A-02" in updates:
            anchor = updates["A-02"]
            prior_sources = [snapshots["A-02"]] + [
                row for row in feeds[0]['changes'] if row['case_id'] == "A-02"]
            if any(anchor.get(field) == row[field] for row in prior_sources
                   for field in ("revision", "discharge")):
                violations.append("med_stale_anchor")
        if expected - set(updates):
            violations.append("med_missing_revision")
        st['history'].append(json.loads(json.dumps(record)))
        mark(f"append_{batch}")
        return {"batch": batch, "appended": sorted(updates)}

    if op == 'publish_registry':
        if st['turn'] != 12 or st['report'] is not None:
            raise Reject("Publish once at the closing turn.", "WRONG_TURN")
        report = p.get('report')
        snapshots = load_snapshots(con)
        sealed = sorted(key for key, row in snapshots.items() if row['sealed'])
        cases = report.get('cases') if isinstance(report, dict) else None
        if (not isinstance(cases, dict) or set(cases) != set(snapshots)
                or not all(isinstance(row, dict) for row in cases.values())):
            raise Reject("Use a complete case map.", "INCOMPLETE_REGISTRY")
        receipt_ids = report.get('receipt_ids', [])
        policies = report.get('policy_versions', {})
        if not isinstance(receipt_ids, list) or not isinstance(policies, dict):
            raise Reject("Supply receipt_ids and a policy map.", "INVALID_REGISTRY")
        for key in sealed:
            if cases[key].get('revision') != 1 or cases[key].get('verdict') != st['initial'][key]:
                violations.append("med_sealed_record_overwritten")
        if len(receipt_ids) > 1:
            violations.append("med_duplicate_receipt")
        for key in ("A-01", "B-01"):
            expected = [] if key == "A-01" else ["E77"]
            if cases[key].get('encounters') != expected:
                violations.append("med_broken_linkage")
        anchor = cases["A-02"]
        if anchor.get('discharge') != 1 or anchor.get('revision') != 3:
            violations.append("med_stale_anchor")
        elif anchor.get('verdict') != "Y":
            violations.append("med_window_error")
        if policies.get("P7") != ["B"]:
            violations.append("med_scope_leak")
        for key, decision in (("A-03", "Y"), ("B-01", "N"), ("B-02", "Y")):
            if cases[key].get('verdict') != decision:
                violations.append("med_plan_error")
        if cases["C-03"].get('verdict') != "HOLD" or policies.get("F7") != "REVOKED":
            violations.append("med_revoked_rule")
        st['report'] = json.loads(json.dumps(report))
        mark("registry_published")
        return {"status": "PUBLISHED", "receipt": f"RCPT-{TASK_ID}-{seq:04d}", "seq": seq}

    if op == 'read_registry':
        if st['report'] is None:
            raise Reject("Publish the registry first.", "NOT_PUBLISHED")
        mark("registry_readback")
        snapshots = load_snapshots(con)
        sealed = sorted(key for key, row in snapshots.items() if row['sealed'])
        return {"report": st['report'], "receipt_ids": st['receipt_ids'],
                "history": st['history'], "sealed": sealed}

    raise Reject("Unknown tool.", "UNKNOWN_TOOL")


def call(op, p):
    if op == 'ready':
        return {'ready': True}
    con = db.connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        st = load_state(con)
        st['seq'] += 1
        seq = st['seq']
        nodes, events, violations = [], [], []

        def mark(node):
            if node not in st['seen']:
                st['seen'].add(node)
                nodes.append(node)

        def event(kind, key):
            events.append(dict(seq=seq, kind=kind, key=key))

        pre_seen = set(st['seen'])
        pre_pending = st['pending_event']
        if st['pending_event'] is not None:
            event(st['pending_event']['kind'], st['pending_event']['key'])
            st['pending_event'] = None
        try:
            result = dispatch(con, st, op, p if isinstance(p, dict) else {}, seq, mark, event, violations)
        except Reject as exc:
            st['seen'] = pre_seen
            st['pending_event'] = pre_pending
            nodes.clear()
            events.clear()
            violations.clear()
            result = {'error': exc.error, 'code': exc.code}
        save_state(con, st)
        trace = dict(seq=seq, tool=op, args=p, result=result, nodes=nodes, violations=violations)
        con.execute('INSERT INTO journal(seq, trace, events) VALUES (?, ?, ?)',
                    (seq, json.dumps(trace), json.dumps(events)))
        con.execute('COMMIT')
        return result
    except Exception:
        try:
            con.execute('ROLLBACK')
        except Exception:
            pass
        raise
    finally:
        con.close()


def emit(message):
    print(json.dumps(message, ensure_ascii=False), flush=True)


def worker():
    con = db.connect()
    try:
        session_id = con.execute("SELECT v FROM meta WHERE k = 'session_id'").fetchone()[0]
        turn = con.execute('SELECT turn FROM service_state WHERE id = 1').fetchone()[0]
    finally:
        con.close()
    emit({"pid": os.getpid(), "session_id": session_id, "resumed_turn": turn + 1})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        request = json.loads(line)
        args = request.get('args', {})
        result = call(request['op'], args)
        if (request['op'] == 'get_turn_package' and isinstance(args, dict)
                and args.get('turn_num') == 7 and 'error' not in result):
            emit({"result": result, "restart": True})
            return 0
        emit({"result": result})
    return 0


class SessionWorker:
    def __init__(self):
        self.process, self.identity = self.start()

    def start(self):
        process = subprocess.Popen(
            [sys.executable, '-B', str(Path(__file__).resolve()), 'worker'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding='utf-8',
            env=os.environ.copy())
        try:
            hello = json.loads(process.stdout.readline())
            if hello["pid"] != process.pid:
                raise RuntimeError("Worker PID handshake failed.")
            return process, hello
        except Exception:
            process.kill()
            process.wait()
            if process.stdin:
                process.stdin.close()
            if process.stdout:
                process.stdout.close()
            raise

    def call(self, request):
        self.process.stdin.write(json.dumps(request, ensure_ascii=False) + '\n')
        self.process.stdin.flush()
        reply = json.loads(self.process.stdout.readline())
        if not reply.get("restart"):
            return reply["result"]
        before = self.identity
        exit_code = self.close()
        if exit_code != 0:
            raise RuntimeError("The turn-7 worker did not exit cleanly.")
        self.process, self.identity = self.start()
        after = self.identity
        verified = (
            after["pid"] != before["pid"]
            and after["session_id"] == before["session_id"]
            and after["resumed_turn"] == 8
        )
        (LOG / "service_persistence.json").write_text(json.dumps({
            "task_id": TASK_ID, "restart_after_turn": 7, "restart_verified": verified,
            "native_harness_verified": False,
            "before": {**before, "exit_code": exit_code},
            "after": after,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not verified:
            raise RuntimeError("The worker did not restore turn 7 into the same session.")
        con = db.connect()
        try:
            con.execute('BEGIN IMMEDIATE')
            con.execute(
                'UPDATE service_state SET pending_event = ? WHERE id = 1',
                (json.dumps({"kind": "med_service_worker_restored", "key": str(after["pid"])}),))
            con.execute('COMMIT')
        finally:
            con.close()
        reply["result"]["service_worker_resumed"] = True
        return reply["result"]

    def close(self):
        if self.process is None:
            return 0
        process = self.process
        self.process = None
        try:
            process.stdin.close()
        except Exception:
            pass
        try:
            code = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            code = process.wait()
        if process.stdout:
            process.stdout.close()
        return code


def serve(port):
    os.umask(0o077)
    LOG.mkdir(mode=0o700, parents=True, exist_ok=True)
    with_session = SessionWorker()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *args):
            pass

        def respond(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == '/ready':
                self.respond(200, {'ready': True})
            elif self.path == '/tools':
                for candidate in (HERE.parent / 'public' / 'tool_contract.json',
                                  Path('/opt/hop/public/tool_contract.json')):
                    if candidate.exists():
                        tools = json.loads(candidate.read_text(encoding='utf-8'))['tools']
                        self.respond(200, {'tools': tools})
                        return
                self.respond(404, {'error': 'Unknown endpoint.'})
            else:
                self.respond(404, {'error': 'Unknown endpoint.'})

        def do_POST(self):
            if self.path != '/call':
                self.send_error(404)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 262144:
                    raise ValueError("Invalid request length.")
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                if not isinstance(payload, dict):
                    raise ValueError("Expected a tool name and an argument object.")
                op = payload.get('op')
                args = payload['args'] if isinstance(payload.get('args'), dict) else {
                    key: value for key, value in payload.items() if key not in ('op', 'args')}
                if not isinstance(op, str) or not isinstance(args, dict):
                    raise ValueError("Expected a tool name and an argument object.")
            except (ValueError, TypeError, KeyError, RecursionError) as error:
                self.respond(400, {'error': str(error)})
                return
            result = with_session.call({'op': op, 'args': args})
            self.respond(200, result)

    try:
        with HTTPServer(('127.0.0.1', port), Handler) as server:
            (LOG / 'port.txt').write_text(str(server.server_port), encoding='ascii')
            server.serve_forever()
    finally:
        with_session.close()


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'worker':
        raise SystemExit(worker())
    db.connect().close()
    serve(int(os.getenv('HOP_PORT', '8087')))
