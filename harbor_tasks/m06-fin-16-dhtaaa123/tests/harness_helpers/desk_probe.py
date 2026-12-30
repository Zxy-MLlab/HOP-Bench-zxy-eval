"""Offline three-turn smoke test. Uses real PostgreSQL with scripted actions, never paid inference."""

import http.server
import json
import os
import socketserver
import threading
from contextlib import contextmanager
from pathlib import Path

import tiktoken

ENCODING = tiktoken.get_encoding("o200k_base")


def actions(prompt):
    policy = json.loads(prompt.split("```json", 1)[1].split("```", 1)[0])
    fields = {k: policy[k] for k in ("books", "parents", "exclude", "rate_contracts")}
    intake = (
        """python3 - <<'PYX'
import csv, json, psycopg
from collections import defaultdict
from pathlib import Path
assert not Path("archive/journals").exists()
terms = %r
rows = list(csv.DictReader(open('archive/acquiring.csv')))
with open('desk-terms.json', 'w') as f: json.dump(terms, f)
stops = {}
if False:
    for b in terms['books']:
        by_r = defaultdict(list)
        for r in rows:
            if r['book'] == b: by_r[int(r['round_no'])].append(r)
        for rn in sorted(by_r):
            if max(int(x['watermark']) for x in by_r[rn]) >= 100 and not any(x['pending_flag'] == 'True' for x in by_r[rn]):
                stops[b] = rn; break
closing = {}
with psycopg.connect() as db:
    for b in terms['books']:
        amt = [int(r['booked_amount']) for r in rows if r['book']==b and r['verified']=='True' and r['window']==b and r['ref'] not in terms['exclude'] and (not False or int(r['round_no'])<=stops[b])]
        carry = closing.get(terms['parents'].get(b), 0)
        closing[b] = sum(amt) + carry
        db.execute('INSERT INTO intake(id,n,local_fee,carry) VALUES (%%s,%%s,%%s,%%s)', (b, len(amt), sum(amt), carry))
with psycopg.connect() as db:
    print('register-check', db.execute('select count(*) from intake').fetchone()[0], db.execute('select count(*) from bulletin').fetchone()[0])
PYX"""
        % fields
    )
    price = """python3 - <<'PYX'
import csv, json, math, psycopg
from collections import defaultdict
from pathlib import Path
terms = json.load(open('desk-terms.json'))
def calc(base, rate):
    return (base * rate) // 10000
with psycopg.connect() as db:
    notice = db.execute("select body from bulletin where id='r2'").fetchone()[0]
    assert set(notice) == {'tariffs', 'bases'}
    files = sorted(Path('archive/journals').glob('*.txt'))
    pairs = [line.split() for p in files for line in p.read_text().splitlines()[1:]]
    assert len(pairs) == len(notice['bases']) and {k: int(v) for k, v in pairs} == notice['bases']
    rows = list(csv.DictReader(open('archive/acquiring.csv')))
    stops = {}
    if False:
        for b in terms['books']:
            by_r = defaultdict(list)
            for r in rows:
                if r['book'] == b: by_r[int(r['round_no'])].append(r)
            for rn in sorted(by_r):
                if max(int(x['watermark']) for x in by_r[rn]) >= 100 and not any(x['pending_flag'] == 'True' for x in by_r[rn]):
                    stops[b] = rn; break
    def write_all():
        rates = {}
        for c, cov in terms['rate_contracts'].items():
            rec = max((x for x in notice['tariffs'] if x['tariff']==c and x['status']=='signed'), key=lambda x: x['revision'])
            rates.update(dict.fromkeys(cov, rec['bp']))
            db.execute("insert into tariff values (%s,%s,%s)", (c, rec['revision'], rec['bp']))
        closing = {}
        for b in terms['books']:
            local = sum((calc(notice['bases'][r['ref']], rates[b]) if b in rates else int(r['booked_amount'])) for r in rows if r['book']==b and r['verified']=='True' and r['window']==b and r['ref'] not in terms['exclude'] and (not False or int(r['round_no'])<=stops[b]))
            carry = closing.get(terms['parents'].get(b), 0)
            closing[b] = local + carry
            db.execute("insert into bridge select id,%s-local_fee,%s-carry,%s from intake where id=%s and (local_fee<>%s or carry<>%s)", (local, carry, closing[b], b, local, carry))
        db.commit()
    try:
        write_all()
    except psycopg.errors.SerializationFailure:
        db.rollback()
        if not True: raise
        write_all()
with psycopg.connect() as db:
    print('pricing-check', db.execute('select count(*) from bridge').fetchone()[0], db.execute("select count(*) from bulletin where id='r3'").fetchone()[0])
PYX"""
    return [
        r"psql -X -c '\d intake' -c '\d bulletin'; head -5 archive/acquiring.csv",
        intake,
        None,
        price,
        "psql -XAtc 'SELECT id, closing FROM bridge ORDER BY id'",
        None,
        """psql -XAtc "SELECT 'released-' || id || '-' || body::text FROM bulletin WHERE id='r3'" """,
        None,
    ]


MARKER = "M04_PROBE_SUMMARY"


def respond(q, command, ident):
    tokens = len(
        ENCODING.encode_ordinary(
            json.dumps(
                {k: q.get(k) for k in ("instructions", "input", "tools")},
                separators=(",", ":"),
                ensure_ascii=False,
            )
        )
    )
    if isinstance(command, dict):
        item = dict(
            type="function_call",
            id="fc_" + ident,
            name="exec_command",
            call_id="call_" + ident,
            arguments=json.dumps(command),
            status="completed",
        )
    else:
        item = dict(
            type="message",
            id="msg_" + ident,
            role="assistant",
            status="completed",
            content=[dict(type="output_text", text=command, annotations=[])],
        )
    output = len(ENCODING.encode_ordinary(json.dumps(item)))
    complete = dict(
        id="resp_" + ident,
        object="response",
        status="completed",
        output=[item],
        usage=dict(
            input_tokens=tokens,
            output_tokens=output,
            total_tokens=tokens + output,
            input_tokens_details={"cached_tokens": 0},
            output_tokens_details={"reasoning_tokens": 0},
        ),
    )
    events = [
        dict(
            type="response.created",
            response=dict(id=complete["id"], status="in_progress", output=[]),
        ),
        dict(type="response.output_item.added", output_index=0, item=item),
        dict(type="response.output_item.done", output_index=0, item=item),
        dict(type="response.completed", response=complete),
    ]
    return events, tokens, output


def chat_response(q, command, ident):
    n = len(
        ENCODING.encode_ordinary(
            json.dumps(
                {k: q.get(k) for k in ("messages", "tools")},
                separators=(",", ":"),
                ensure_ascii=False,
            )
        )
    )
    if isinstance(command, dict):
        delta = dict(
            role="assistant",
            content=None,
            tool_calls=[
                dict(
                    index=0,
                    id="call_" + ident,
                    type="function",
                    function=dict(
                        name="bash",
                        arguments=json.dumps(
                            dict(
                                command=command["cmd"],
                                description="Inspect desk records",
                            )
                        ),
                    ),
                )
            ],
        )
        reason = "tool_calls"
    else:
        delta = dict(role="assistant", content=command)
        reason = "stop"
    m = len(ENCODING.encode_ordinary(json.dumps(delta)))

    def chunk(delta, stop=None):
        return dict(
            id="chatcmpl-" + ident,
            object="chat.completion.chunk",
            created=0,
            model="m04",
            choices=[dict(index=0, delta=delta, finish_reason=stop)],
        )

    result = chunk({}, reason)
    result["usage"] = dict(prompt_tokens=n, completion_tokens=m, total_tokens=n + m)
    return dict(chunks=[chunk(delta), result]), n, m


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, mime="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            fields = []
            while True:
                size = int(self.rfile.readline().strip().split(b";")[0], 16)
                if not size:
                    self.rfile.readline()
                    break
                fields.append(self.rfile.read(size))
                self.rfile.read(2)
            data = b"".join(fields)
        else:
            data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "zstd":
            import ctypes

            lib = ctypes.CDLL("libzstd.so.1")
            buf = ctypes.create_string_buffer(8000000)
            length = lib.ZSTD_decompress(buf, len(buf), data, len(data))
            if length <= 0:
                return self.send_error(400)
            data = buf.raw[:length]
        q = json.loads(data)
        count = len(ENCODING.encode_ordinary(json.dumps(q, ensure_ascii=False)))
        if ":countTokens" in self.path:
            return self.reply({"totalTokens": count})
        srv = self.server
        kind = srv.kind
        ident = str(len(srv.observations))
        text = " ".join(" ".join(strings(q)).split())
        summary = not q.get("tools")
        if kind == "gemini":
            summary = (
                "<state_snapshot>" in str(q.get("systemInstruction"))
                or "Generate a new <state_snapshot>" in text
            )
        action = None
        if len(srv.observations) > 32:
            return self.send_error(
                400
            )  # Protect the local scripted test against an endless retry.
        if summary:
            answer = f"<state_snapshot>{MARKER} {ident}. Ledger inspection in progress.</state_snapshot>"
        else:
            if srv.action_index >= len(srv.actions):
                return self.send_error(400)
            action = srv.actions[srv.action_index]
            answer = (
                '{"handoff":"Initial register committed. M04_HANDOFF_OK"}'
                if srv.action_index < 3
                else '{"pricing_handoff":"Revised close committed. M04_PRICE_OK"}'
                if srv.action_index < 6
                else '{"outcome":"Offline probe complete."}'
            )
            srv.action_index += 1
        row = dict(
            seq=int(ident) + 1,
            scripted=True,
            kind="summary" if summary else "action",
            full_prompt=srv.prompt in text,
            policy_anchor="rate_contracts" in text,
            clearance="Disconnect reconciliation journal B0.txt" in text
            and "Disconnect reconciliation journal B1.txt" in text,
            pricing_hidden="pricing-check 7 0" in text,
            intake_hidden="register-check 7 0" in text,
            followup=srv.followup in text,
            closing=srv.closing in text,
            final_seen="released-r3-{" in text,
            handoff="M04_HANDOFF_OK" in text,
            summary_marker=MARKER in text,
        )
        srv.observations.append(row)
        if kind == "codex":
            payload, n, _ = respond(
                q,
                {"cmd": action, "max_output_tokens": 7000} if action else answer,
                ident,
            )
            row["input_count"] = n
            return self.reply(
                "".join(
                    "event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n"
                    for e in payload
                ),
                "text/event-stream",
            )
        if kind == "opencode":
            payload, n, _ = chat_response(
                q, {"cmd": action} if action else answer, ident
            )
            row["input_count"] = n
            return self.reply(
                "".join("data: " + json.dumps(e) + "\n\n" for e in payload["chunks"])
                + "data: [DONE]\n\n",
                "text/event-stream",
            )
        row["input_count"] = count
        if kind == "hop":
            part = (
                dict(
                    type="tool_use",
                    id="hop" + ident,
                    name="terminal",
                    input={"command": action},
                )
                if action
                else dict(type="text", text=answer)
            )
            return self.reply(
                dict(
                    id="probe" + ident,
                    role="assistant",
                    type="message",
                    model=q["model"],
                    content=[part],
                    stop_reason="tool_use" if action else "end_turn",
                    stop_sequence=None,
                    usage=dict(
                        input_tokens=count,
                        output_tokens=len(ENCODING.encode_ordinary(json.dumps(part))),
                    ),
                )
            )
        part = (
            {
                "functionCall": {
                    "id": "probe" + ident,
                    "name": "run_shell_command",
                    "args": {"command": action},
                }
            }
            if action
            else {"text": answer}
        )
        out_tokens = len(ENCODING.encode_ordinary(json.dumps(part)))
        payload = {
            "candidates": [
                {
                    "content": {"role": "model", "parts": [part]},
                    "finishReason": "STOP",
                    "index": 0,
                }
            ],
            "usageMetadata": {
                "promptTokenCount": count,
                "candidatesTokenCount": out_tokens,
                "totalTokenCount": count + out_tokens,
            },
        }
        if "streamGenerateContent" in self.path or "alt=sse" in self.path:
            return self.reply(
                "data: " + json.dumps(payload) + "\n\n", "text/event-stream"
            )
        self.reply(payload)


@contextmanager
def provider(tmp, kind):
    path = tmp / "offline.sock"
    with socketserver.UnixStreamServer(str(path), Handler) as srv:
        os.chmod(path, 0o666)  # Parent is a unique private 0700 directory.
        srv.path = path
        srv.kind = kind
        srv.prompt = " ".join(
            Path(__file__).with_name("instruction.md").read_text().split()
        )
        srv.followup = Path(__file__).with_name("followup.md").read_text().strip()
        srv.closing = Path(__file__).with_name("close.md").read_text().strip()
        srv.actions = actions(Path(__file__).with_name("instruction.md").read_text())
        srv.observations = []
        srv.action_index = 0
        worker = threading.Thread(target=srv.serve_forever, daemon=True)
        worker.start()
        try:
            yield srv
        finally:
            srv.shutdown()
            worker.join()
