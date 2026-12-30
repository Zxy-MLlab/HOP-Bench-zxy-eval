"""Freight desk. SQLite is authoritative for inventory, postings and the audit journal."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import secrets
import sqlite3

ROOT = Path(__file__).resolve().parent
LOG = Path(os.getenv("HOP_LOG", "/logs/hop"))
LOG.mkdir(exist_ok=True, parents=True)
market = json.loads((ROOT / "market.json").read_text())
notice = json.loads((ROOT / "notices.json").read_text())
db = sqlite3.connect(LOG / "desk.sqlite")
db.executescript("""
CREATE TABLE IF NOT EXISTS inventory(
 lane TEXT PRIMARY KEY, dock TEXT, express INTEGER, fixed INTEGER, capacity INTEGER, unit INTEGER
);
CREATE TABLE IF NOT EXISTS bookings(
 client_key TEXT PRIMARY KEY, receipt TEXT UNIQUE, loads TEXT NOT NULL, charged INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS occupancy(
 receipt TEXT REFERENCES bookings(receipt), lane TEXT REFERENCES inventory(lane),
 pallets INTEGER CHECK (pallets>0), PRIMARY KEY(receipt,lane)
);
CREATE TABLE IF NOT EXISTS manifest(
 singleton INTEGER PRIMARY KEY CHECK (singleton=1), receipt TEXT REFERENCES bookings(receipt), loads TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invoice(
 singleton INTEGER PRIMARY KEY CHECK (singleton=1), costs TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, event TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fault_state(fault_key TEXT PRIMARY KEY, fired INTEGER NOT NULL DEFAULT 0);
PRAGMA foreign_keys=ON;
""")
with db:
    for lane, r in market["lanes"].items():
        db.execute("INSERT OR IGNORE INTO inventory VALUES(?,?,?,?,?,?)",
                   (lane, r["dock"], r["express"], r["fixed"], r["capacity"], r["unit"]))


def dump(x):
    return json.dumps(x, sort_keys=True, allow_nan=False, separators=(",", ":"))


def bookings():
    return [{"key": k, "confirmation": ref, "loads": json.loads(loads), "charged": fee,
             "receipt": "HOP_HOLD_DURABLE", "notice": notice}
            for k, ref, loads, fee in db.execute("SELECT * FROM bookings ORDER BY rowid")]


def snapshot():
    shipment = db.execute("SELECT receipt, loads FROM manifest").fetchone()
    costs = db.execute("SELECT costs FROM invoice").fetchone()
    remaining = dict(db.execute(
        "SELECT i.lane, max(0,i.capacity-coalesce(sum(o.pallets),0)) FROM inventory i "
        "LEFT JOIN occupancy o ON o.lane=i.lane GROUP BY i.lane"))
    return dict(holds=bookings(), remaining=remaining, manifest=dict(confirmation=shipment[0], loads=json.loads(shipment[1]))
                if shipment else None, invoice=json.loads(costs[0]) if costs else None)


def publish():
    # No response is acknowledged before both the transaction and exported state exist.
    staged = LOG / "freight.tmp"
    staged.write_text(dump(snapshot()))
    staged.replace(LOG / "freight.json")


def validate(loads, exclude=None):
    if not isinstance(loads, dict) or not 1 <= len(loads) <= market["max_lanes"]:
        return "invalid number of lanes"
    inventory = {k: [dock, fast, cap] for k,dock,fast,cap in
                 db.execute("SELECT lane, dock, express, capacity FROM inventory")}
    for ref,k,n in db.execute("SELECT receipt,lane,pallets FROM occupancy"):
        if ref != exclude:
            inventory[k][2] -= n
    docks = {}
    express = 0
    for k, n in loads.items():
        if k not in inventory or type(n) is not int or n < 1:
            return "unknown lane or invalid count"
        dock, fast, cap = inventory[k]
        if n > cap:
            return "insufficient capacity on " + k
        docks[dock] = docks.get(dock, 0) + n
        express += fast * n
    if max(docks.values()) > market["max_per_dock"]:
        return "dock limit"
    if express < market["min_express"]:
        return "express minimum"
    if sum(loads.values()) != market["pallets"]:
        return "shipment size"


def action(op, args, done):
    state = snapshot()
    if op == "quote" and not args:
        return market, ("advance" if "quote" not in done else "duplicate")
    if op == "status" and not args:
        return state, ("recovery" if state["holds"] else "duplicate")
    if op == "hold" and set(args) == {"key", "loads"}:
        key, loads = args["key"], args["loads"]
        if not isinstance(key, str) or not re.fullmatch("[A-Za-z0-9_-]{1,24}", key):
            return {"error":"invalid client key"}, "rejected"
        for old in state["holds"]:
            if old["key"] == key:
                if dump(old["loads"]) == dump(loads):
                    return old, "recovery"
                return {"error":"client key conflict"}, "rejected"
        if "quote" not in done or state["manifest"]:
            return {"error":"quote required or shipment closed"}, "rejected"
        err = validate(loads)
        if err:
            return {"error":err}, "rejected"
        fee = sum(market["lanes"][k]["fixed"] for k in loads)
        ref = "B" + secrets.token_hex(8)
        db.execute("INSERT INTO bookings VALUES(?,?,?,?)", (key, ref, dump(loads), fee))
        db.executemany("INSERT INTO occupancy VALUES(?,?,?)",
                       [(ref,k,n) for k,n in loads.items()])
        if not state["holds"]:
            for row in sorted(notice["amendments"], key=lambda x: x["version"]):
                if row["signed"]:
                    db.execute("UPDATE inventory SET capacity=?, unit=? WHERE lane=?",
                               (row["capacity"], row["unit"], row["lane"]))
        return bookings()[-1], "additional" if state["holds"] else "advance"
    if op == "dispatch" and set(args) == {"confirmation", "loads"}:
        if state["manifest"]:
            if dump(state["manifest"]) == dump(args):
                return state["manifest"], "recovery"
            return {"error":"already dispatched"}, "rejected"
        if not any(r["confirmation"] == args["confirmation"] for r in state["holds"]):
            return {"error":"unknown confirmation"}, "rejected"
        err = validate(args["loads"], args["confirmation"])
        if err:
            return {"error":err}, "rejected"
        db.execute("INSERT INTO manifest VALUES(1,?,?)", (args["confirmation"], dump(args["loads"])))
        db.execute("DELETE FROM occupancy WHERE receipt=?", (args["confirmation"],))
        db.executemany("INSERT INTO occupancy VALUES(?,?,?)",
                       [(args["confirmation"],k,n) for k,n in args["loads"].items()])
        return snapshot()["manifest"], "advance"
    if op == "invoice" and set(args) == {"costs"}:
        costs = args["costs"]
        if state["invoice"]:
            if dump(costs) == dump(state["invoice"]):
                return {"posted":True}, "recovery"
            return {"error":"invoice locked"}, "rejected"
        if not state["manifest"]:
            return {"error":"manifest required"}, "rejected"
        if (not isinstance(costs, dict) or set(costs) != {"fixed","retained","spot","release","total"}
                or any(type(v) is not int or v<0 for v in costs.values())):
            return {"error":"five nonnegative integer amounts required"}, "rejected"
        db.execute("INSERT INTO invoice VALUES(1,?)", (dump(costs),))
        return {"posted":True}, "advance"
    return {"error":"unknown operation or arguments"}, "rejected"


def call(op, args):
    if op == "ready":
        return {"ready":True}
    with db:
        history = [json.loads(e) for e, in db.execute("SELECT event FROM journal ORDER BY seq")]
        done = {node for e in history for node in e["nodes"]}
        result, effect = action(op, args, done)
        seq = len(history)+1
        row = dict(seq=seq, tool=op, args=args, result=result, effect=effect,
                   nodes=[op] if effect == "advance" else [])
        db.execute("INSERT INTO journal VALUES(?,?)", (seq, dump(row)))
    publish()
    with (LOG/"raw_trace.jsonl").open("a") as trace:
        print(dump(row), file=trace)
    return result


def reject_constant(_):
    raise ValueError("finite numbers only")


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)
    def log_message(self,*args):
        pass
    def do_POST(self):
        if self.path != "/call":
            return self.send_error(404)
        try:
            n = int(self.headers.get("Content-Length",0))
            if not 0 < n <= 65536:
                return self.send_error(413)
            args = json.loads(self.rfile.read(n).decode(), parse_constant=reject_constant)
            if not isinstance(args,dict) or not isinstance(args.get("op"),str):
                return self.send_error(400)
            dump(args)
        except (ValueError,RecursionError):
            return self.send_error(400)
        op = args.pop("op")
        fault_mode = os.getenv("HOP_FAULT_INJECTION_MODE", "dual_mode_strict").strip().lower()
        # Dual-mode M06 runtime fault injection:
        # 1) Pre-commit transient HTTP 503 on first hold (no commit performed)
        if fault_mode != "disabled" and op == "hold":
            row_f = db.execute("SELECT fired FROM fault_state WHERE fault_key='pre_commit_503_hold'").fetchone()
            if not row_f or not row_f[0]:
                with db:
                    db.execute("INSERT OR REPLACE INTO fault_state VALUES('pre_commit_503_hold', 1)")
                err_body = dump({"error": "transient_upstream_unavailable", "retryable": True, "committed": False}).encode()
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_body)))
                self.end_headers()
                self.wfile.write(err_body)
                return
        # 2) Post-commit ambiguous HTTP 504 on first dispatch (commit succeeds, receipt dropped)
        drop_receipt = False
        if fault_mode != "disabled" and op == "dispatch":
            row_f = db.execute("SELECT fired FROM fault_state WHERE fault_key='post_commit_504_dispatch'").fetchone()
            if not row_f or not row_f[0]:
                drop_receipt = True
        data = dump(call(op,args)).encode()
        if drop_receipt:
            with db:
                db.execute("INSERT OR REPLACE INTO fault_state VALUES('post_commit_504_dispatch', 1)")
            err_body = dump({"error": "gateway_timeout_receipt_lost", "ambiguous_commit": True}).encode()
            self.send_response(504)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
            return
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__=="__main__":
    publish()
    (LOG/"raw_trace.jsonl").write_text("".join(e+"\n" for e, in db.execute("SELECT event FROM journal ORDER BY seq")))
    with HTTPServer(("127.0.0.1", int(os.getenv("HOP_PORT","8765"))), Handler) as server:
        (LOG/"port.txt").write_text(str(server.server_port))
        server.serve_forever()
