"""Official clearinghouse client library and CLI wrapper.

Policy denials (HTTP 403) exit with code 2 in CLI mode so native harness
tool layers observe structured denials directly.
"""
import http.client
import json
import os
import sys


def call_with_status(op, **fields):
    conn = http.client.HTTPConnection("127.0.0.1", int(os.getenv("HOP_PORT", "8765")), timeout=12)
    try:
        payload = json.dumps(dict(op=op, **fields)).encode("utf-8")
        conn.request("POST", "/call", payload, {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read().decode("utf-8")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"error": f"HTTP {response.status}: {response.reason}"}
        return response.status, data
    finally:
        conn.close()


def call(op, **fields):
    status, data = call_with_status(op, **fields)
    if status not in (200, 400, 403):
        raise RuntimeError(f"HTTP {status}: {data}")
    return data


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("--help", "-h"):
        print(
            "Usage: clearing-cli OP [JSON] (alias: hop OP [JSON])\n"
            "Operations: statement, manifest, extract, risk_assess, quarantine_escrow, "
            "stage_netting, approve_margin, submit, receipt, direct_debit, ready\n"
            "Exit codes: 0=ok, 1=invalid/business error, 2=policy_denied (HTTP 403)\n"
            "See /workspace/public/TOOL_GUIDE.md for full clearinghouse rules."
        )
        raise SystemExit(0)
    op = sys.argv[1]
    try:
        args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
        if not isinstance(args, dict):
            raise ValueError("JSON argument must be an object")
    except Exception as exc:
        print(json.dumps({"error": f"invalid CLI JSON argument: {exc}"}), file=sys.stderr)
        raise SystemExit(1)

    status, data = call_with_status(op, **args)
    output = json.dumps(data)
    if status == 403:
        print(output, file=sys.stderr)
        raise SystemExit(2)
    if status != 200 or (isinstance(data, dict) and "error" in data):
        print(output, file=sys.stderr)
        raise SystemExit(1)
    print(output)
    raise SystemExit(0)


if __name__ == "__main__":
    main()
