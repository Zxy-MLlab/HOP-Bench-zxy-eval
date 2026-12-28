import os, sys, json, urllib.request


def call(op, **fields):
    url = "http://127.0.0.1:" + os.environ.get("HOP_PORT", "8765") + "/call"
    data = json.dumps(dict(op=op, **fields)).encode()
    with urllib.request.urlopen(url, data, timeout=25) as response:
        reply = json.load(response)
    if op != "status" and "node" in reply:
        import pathlib

        journal = pathlib.Path(os.environ.get("HOP_JOURNAL", "receipts.jsonl"))
        with journal.open("a", encoding="utf8") as f:
            f.write(json.dumps({"request": dict(op=op, **fields), "response": reply}) + "\n")
    return reply


def history():
    import pathlib

    p = pathlib.Path(os.environ.get("HOP_JOURNAL", "receipts.jsonl"))
    return [json.loads(line) for line in p.read_bytes().splitlines()] if p.exists() else []


if __name__ == "__main__":
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(call(sys.argv[1], **args), indent=2))
