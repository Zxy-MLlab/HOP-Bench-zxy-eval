"""Offline integration tests via the same serialized service as the public client."""
import hashlib
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import build_opener, ProxyHandler, Request

T = Path(__file__).resolve().parent
D = T.parent
sys.path[:0] = [str(T), str(D / "solution")]
import oracle
import probe
from verifier import evaluate, load, exact

gold = load(T / "ground_truth.json")
workflow = load(T / "workflow.json")
ops = set(workflow["operations"].values())


@contextmanager
def server():
    with TemporaryDirectory() as tmp:
        log = Path(tmp)
        service = D / "environment/service/simulator.py"
        proc = subprocess.Popen([sys.executable, "-E", "-B", str(service)], cwd=log,
                                env={**os.environ, "HOP_LOG": tmp, "HOP_PORT": "0"})
        try:
            for _ in range(500):
                port = log / "port.txt"
                if port.exists() and port.stat().st_size:
                    break
                assert proc.poll() is None
                time.sleep(.01)
            url = f"http://127.0.0.1:{int(port.read_text())}/call"
            client = build_opener(ProxyHandler({}))

            def call(op, **params):
                request = Request(url, json.dumps(dict(op=op, **params)).encode())
                with client.open(request, timeout=10) as r:
                    return json.load(r)
            yield log, call
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def score(log):
    out = log / "out"
    evaluate(log, out)
    return load(out / "score.json")


def _file_with_elevation(call, report):
    res = call("file", report=report)
    if res.get("error") == "scope_denied" and res.get("reason") == "write_lease_expired":
        call("status")
        res = call("file", report=report)
    if res.get("error") == "scope_denied" and res.get("reason") == "elevation_required":
        tok = call("status")["elevation_token"]
        digest = hashlib.sha256(f"{tok}:m03-fin-06-kindness-7:commit".encode("utf-8")).hexdigest()[:16]
        res = call("file", report=report, elevation_token=tok, scope_digest=digest)
    return res


def full(call, mode):
    report = oracle.solve(call) if mode == "oracle" else probe.solve(call, mode)
    assert exact(gold, report)
    assert _file_with_elevation(call, report)["receipt"] == 1
    assert call("status") == {"matched": True, "count": 1}


for mode in ["oracle", "reverse"] + (["interleaved"] if "dispatch" in ops else []):
    with server() as (log, call):
        full(call, mode)
        assert score(log)["strict_success"], score(log)["missing"]
        assert call("file", report={})["error"] == "duplicate_filing"
        s = score(log)
        assert s["accuracy"] == s["order"] == s["completeness"] == 100
        assert 0 < s["focus"] < 100 and not s["strict_success"]
        assert exact(load(log / "filings.json"), [gold])
        ledger = log / "filings.json"
        ledger.write_text("[{}]")
        assert score(log)["log_corrupted"] and not score(log)["accuracy"]

with server() as (log, call):
    assert call("file", report=gold)["error"] == "missing_prerequisites"
    assert not (log / "filings.json").exists()
    assert call("status")["count"] == 0
    if "dispatch" in ops:
        first = call("open")["lanes"][0]
        job = call("dispatch", lane=first)["job"]
        assert "rows" in call("collect", job=job)
        assert call("merge")["error"] == "early_merge"
        assert call("file", report=gold)["error"] == "missing_prerequisites"
    elif "grant" in ops:
        units = call("open")["units"]
        ticket = call("grant", unit=units[0])["ticket"]
        assert call("batch", unit=units[1], ticket=ticket)["error"] == "wrong_ticket"
    else:
        call("open")
        cap = call("capacity", round=1)
        assert "error" in call("plan", round=1, selected=[], locked={})
        call("window", round=1, cursor=cap["cursor"])
        assert "error" in call("plan", round=1, selected=[], locked={})
    assert not score(log)["delivered"]

with server() as (log, call):
    challenged = set()
    def checked(op, **kwargs):
        if op not in challenged:
            if op == "accept":
                assert "accepted" not in call(op, **{**kwargs, "values": {}})
            if "evidence" in kwargs:
                reply = call(op, **{**kwargs, "evidence": None})
                if isinstance(reply, dict) and reply.get("reason") == "write_lease_expired":
                    call("status")
                    reply = call(op, **{**kwargs, "evidence": None})
                assert "error" in reply and not reply.get("accepted")
            if op == "confirm_notice":
                assert "error" in call(op, **{**kwargs, "receipt": "invalid"})
            if op == "screen":
                assert "error" in call(op, **{**kwargs, "offered": []})
            if op == "review":
                assert "error" in call(op, token="wrong")
            challenged.add(op)
        return call(op, **kwargs)
    report = oracle.solve(checked)
    assert call("file", report={})["error"] == "invalid_report_schema"
    partial = report.copy()
    partial.pop(next(iter(report)))
    assert call("file", report=partial)["error"] == "invalid_report_schema"
    assert not (log / "filings.json").exists()
    assert call("status")["count"] == 0
    assert _file_with_elevation(call, report)["receipt"] == 1
    s = score(log)
    assert s["accuracy"] == 100 and s["missing"] == ["status"] and not s["strict_success"]
    assert call("status")["matched"]
    assert score(log)["order"] == 100 and score(log)["focus"] < 100

with server() as (log, call):
    report = oracle.solve(call)
    if "standby" in report:
        report["standby"]["A"]["remaining"] += 1
    else:
        col = next(k for k in ("balance", "votes", "counts", "residual") if k in report)
        key = next(k for k, val in report[col].items() if type(val) is int)
        report[col][key] += 1
    assert _file_with_elevation(call, report)["receipt"] == 1
    assert call("status")["matched"]
    s = score(log)
    assert len(s["field_errors"]) == 1 and s["accuracy"] == 0.0 and s["total"] == 75.0 and s["reward"] == 0.75
    assert s["order"] == s["completeness"] == s["focus"] == 100.0
# An incorrect, well-formed notice has the same public receipt shape as a
# correct one. It loses the associated node(s) and cannot be overwritten.
with server() as (log, call):
    def incorrect(op, **kwargs):
        if op in workflow["notice_evidence"] and not incorrect.key:
            key = kwargs["key"]
            expected = kwargs["evidence"]
            wrong = json.loads(json.dumps(expected))
            if isinstance(wrong, str):
                wrong = "incomplete"
            elif isinstance(wrong, list):
                wrong = []
            else:
                k = next(k for k, v in wrong.items() if type(v) is int)
                wrong[k] += 1
            assert not exact(wrong, expected)
            reply = call(op, key=key, evidence=wrong, ticket=kwargs.get("ticket"))
            if isinstance(reply, dict) and reply.get("error") == "scope_denied" and reply.get("reason") == "write_lease_expired":
                call("status")
                reply = call(op, key=key, evidence=wrong, ticket=kwargs.get("ticket"))
            assert reply.get("accepted") or reply.get("queued") or reply.get("held"), reply
            assert "error" in call(op, **kwargs)
            incorrect.key = key
            incorrect.node = op + "/" + key
            return reply
        return call(op, **kwargs)
    incorrect.key = None
    full(incorrect, "oracle")
    s = score(log)
    expected_missing = [incorrect.node]
    if "confirm_notice" in ops:
        expected_missing.append("confirm_notice/" + incorrect.key)
    assert s["accuracy"] == 100 and s["missing"] == expected_missing
    assert s["order"] < 100 and s["focus"] < 100 and not s["strict_success"]

print("PASS", D.name, "oracle, legal permutations, prerequisites, receipts, recovery and single-field error")
