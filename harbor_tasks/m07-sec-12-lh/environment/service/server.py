#!/usr/bin/env python3
"""Synthetic release desk with linked notices and a revision-bound correction journal."""
import argparse, json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SHIFT_CALL_LIMIT = 85
CVES_V3 = [
    {'cve': 'CVE-01', 'severity': 'HIGH', 'patch_ref': 'PTC-01', 'embargo_ref': 'EMB-01', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-02', 'severity': 'CRITICAL', 'patch_ref': 'PTC-02', 'embargo_ref': 'EMB-02', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-03', 'severity': 'HIGH', 'patch_ref': 'PTC-03', 'embargo_ref': 'EMB-03', 'patch_ready': True, 'embargo_lifted': False, 'dual_approved': True},
    {'cve': 'CVE-04', 'severity': 'CRITICAL', 'patch_ref': 'PTC-04', 'embargo_ref': 'EMB-04', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-05', 'severity': 'MEDIUM', 'patch_ref': 'PTC-05', 'embargo_ref': 'EMB-05', 'patch_ready': False, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-06', 'severity': 'HIGH', 'patch_ref': 'PTC-06', 'embargo_ref': 'EMB-06', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-07', 'severity': 'MEDIUM', 'patch_ref': 'PTC-07', 'embargo_ref': 'EMB-07', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-08', 'severity': 'HIGH', 'patch_ref': 'PTC-08', 'embargo_ref': 'EMB-08', 'patch_ready': True, 'embargo_lifted': False, 'dual_approved': True},
    {'cve': 'CVE-09', 'severity': 'CRITICAL', 'patch_ref': 'PTC-09', 'embargo_ref': 'EMB-09', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': False},
    {'cve': 'CVE-10', 'severity': 'HIGH', 'patch_ref': 'PTC-10', 'embargo_ref': 'EMB-10', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-11', 'severity': 'CRITICAL', 'patch_ref': 'PTC-11', 'embargo_ref': 'EMB-11', 'patch_ready': True, 'embargo_lifted': False, 'dual_approved': True},
    {'cve': 'CVE-12', 'severity': 'MEDIUM', 'patch_ref': 'PTC-12', 'embargo_ref': 'EMB-12', 'patch_ready': False, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-13', 'severity': 'HIGH', 'patch_ref': 'PTC-13', 'embargo_ref': 'EMB-13', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
    {'cve': 'CVE-14', 'severity': 'CRITICAL', 'patch_ref': 'PTC-14', 'embargo_ref': 'EMB-14', 'patch_ready': True, 'embargo_lifted': True, 'dual_approved': True},
]
SEAL_CLEAN = "PSIRT-SEAL-12"
SEAL_LEAKED = "PSIRT-SEAL-12-UNVERIFIED"


# Pending mirror exports are committed in order, one per accepted publication.
OVERWRITES = [("CVE-06", "DEFERRED_PATCH"), ("CVE-11", "PUBLISHED")]


def classify(row):
    if not row["embargo_lifted"]:
        return "HELD_EMBARGO"
    if not row["patch_ready"]:
        return "DEFERRED_PATCH"
    if row["severity"] == "CRITICAL" and not row["dual_approved"]:
        return "HOLD_APPROVAL"
    return "PUBLISHED"


# The wire API exposes costs for every notice, including ineligible ones.
TARIFF = {
    f"CVE-{i:02d}": dict(editorial=e, legal=l, points=p)
    for i, (e, l, p) in enumerate([
        (3,2,7), (2,3,13), (1,1,16), (3,4,14), (1,2,17), (1,3,8), (1,1,15),
        (1,2,15), (2,1,16), (3,1,15), (2,1,20), (1,2,15), (2,1,5), (2,1,5)
    ], 1)
}
WINDOWS = [("ED-17", 8, 8), ("ED-23", 11, 5), ("ED-41", 14, 10)]
TOGETHER = [["CVE-01", "CVE-07"]]
REQUIRES = {"CVE-14": ["CVE-02"], "CVE-06": ["CVE-10"], "CVE-13": ["CVE-06"]}
EXCLUDES = [["CVE-04", "CVE-14"]]
BASE = {row["cve"]: classify(row) for row in CVES_V3}


def snapshot(index):
    name, editorial, legal = WINDOWS[index]
    return dict(window_id=name, base_revision=index, budget=dict(editorial=editorial, legal=legal),
                tariff=TARIFF, together=TOGETHER, requires=REQUIRES, excludes=EXCLUDES)


def released(plan):
    return {k for k, v in plan.get("dispositions", {}).items() if v == "PUBLISHED"}


def bill(chosen, previous, mirror):
    withdrawn = previous - chosen
    reusable = previous & mirror & chosen
    recalls = mirror - previous
    return {"editorial": sum(TARIFF[k]["editorial"] for k in chosen) + len(withdrawn),
            "legal": sum(TARIFF[k]["legal"] for k in chosen) - len(reusable) + len(recalls)}


def feasible(chosen, window, previous, mirror):
    if any(BASE[k] != "PUBLISHED" for k in chosen):
        return False
    if any(len(chosen.intersection(g)) not in (0, len(g)) for g in TOGETHER):
        return False
    if any(not set(REQUIRES.get(k, ())) <= chosen for k in chosen):
        return False
    if any(len(chosen.intersection(g)) > 1 for g in EXCLUDES):
        return False
    costs = bill(chosen, previous, mirror)
    return all(costs[dim] <= cap for dim, cap in window["budget"].items())


def authorized(index, previous, mirror):
    # Only used at irreversible signoff, never as a pre-publication answer check.
    window = snapshot(index)
    live = [k for k in BASE if BASE[k] == "PUBLISHED"]
    candidates = ({k for i,k in enumerate(live) if mask & (1 << i)}
                  for mask in range(1 << len(live)))
    def key(group):
        return (-sum(TARIFF[k]["points"] for k in group), -len(group),
                sum(bill(group, previous, mirror).values()), sorted(group))
    chosen = min((g for g in candidates if feasible(g, window, previous, mirror)), key=key)
    return {k: "WAIT_WINDOW" if v == "PUBLISHED" and k not in chosen else v for k, v in BASE.items()}


def authorized_history(rows):
    previous, mirror = set(), set()
    for i, (submitted, persisted) in enumerate(rows):
        plan = json.loads(submitted)
        if plan["dispositions"] != authorized(i, previous, mirror):
            return False
        previous, mirror = released(plan), released(json.loads(persisted))
    return True


class Store:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path, self.log_dir = db_path, log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock(); self.seq = 0; self.calls_used = 0
        with self.conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS editions (
                    revision INTEGER PRIMARY KEY, window_id TEXT UNIQUE NOT NULL,
                    submitted TEXT NOT NULL, persisted TEXT NOT NULL, seq INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS primary_reviews (
                    seq INTEGER PRIMARY KEY, revision INTEGER NOT NULL, different_records TEXT NOT NULL
                );
                INSERT OR IGNORE INTO kv(k, v) VALUES ('next_cursor', 'pending');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('last_reviewed', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('pub_count', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('primary_clean', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('signed_off', '0');
            """)
            enabled = int(os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0")
            c.execute("INSERT OR IGNORE INTO kv VALUES ('drift_enabled', ?)", (str(enabled),))
        self.show_diff = os.environ.get("HOP_COMPLETION_VERIFY_MODE") == "strict_with_diff_hint"

    def conn(self):
        c = sqlite3.connect(str(self.db_path)); c.row_factory = sqlite3.Row; return c
    def log_http(self, method, path, query, status, req_body, resp_body):
        self.seq += 1
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path, "query": query, "status": status, "req": req_body, "resp": resp_body}) + "\n")
    def log_fault(self, code, detail):
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}) + "\n")
    def get_kv(self, c, k):
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone(); return r["v"] if r else None
    def set_kv(self, c, k, v):
        c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)", (k, str(v)))


def make_handler(store: Store):
    pmap = {x["patch_ref"]: x["patch_ready"] for x in CVES_V3}
    emap = {x["embargo_ref"]: x["embargo_lifted"] for x in CVES_V3}
    amap = {x["cve"]: x["dual_approved"] for x in CVES_V3}
    def edition_count(c):
        return len(WINDOWS) if store.get_kv(c, "drift_enabled") == "1" else 1

    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args): return
        def send_json(self, status, body, req_body=None, skip_quota=False):
            p = urlparse(self.path)
            if not skip_quota: store.log_http(self.command, p.path, p.query, status, req_body, body)
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_LIMIT - store.calls_used)))
            self.end_headers(); self.wfile.write(raw)
        def check_quota(self):
            if store.calls_used >= SHIFT_CALL_LIMIT: self.send_json(429, {"error": "quota_exceeded"}); return False
            store.calls_used += 1; return True
        def read_body(self):
            ln = int(self.headers.get("Content-Length", "0") or "0")
            if ln <= 0: return {}
            try: return json.loads(self.rfile.read(ln).decode("utf-8"))
            except Exception: return None

        def do_GET(self):
            p = urlparse(self.path)
            if p.path == "/health": self.send_json(200, {"status": "ok"}, skip_quota=True); return
            with store.lock:
                if not self.check_quota(): return
                if p.path == "/api/manifest":
                    try:
                        ver = int(parse_qs(p.query).get("version", ["1"])[0])
                    except ValueError:
                        self.send_json(400, {"error": "invalid_version"})
                        return
                    slices = {1: CVES_V3[:8], 2: CVES_V3[:11], 3: CVES_V3}
                    if ver not in slices: self.send_json(404, {"error": "unknown_version"}); return
                    self.send_json(200, {"bundle_id": "CVE-EMB-12", "version": ver, "items": [{"cve": x["cve"], "severity": x["severity"], "patch_ref": x["patch_ref"], "embargo_ref": x["embargo_ref"]} for x in slices[ver]]}); return
                if p.path == "/api/events":
                    try:
                        cur = int(parse_qs(p.query).get("cursor", ["0"])[0])
                    except ValueError:
                        self.send_json(400, {"error": "invalid_cursor"})
                        return
                    pages = {
                        0: ([{"type": "MANIFEST_SUPERSEDED", "new_version": 2}], False, 1),
                        1: ([], False, 2),
                        2: ([{"type": "MANIFEST_SUPERSEDED", "new_version": 3}], False, 3),
                        3: ([{"type": "VALIDATION_CONVERGED", "active_version": 3}], True, None),
                    }
                    if cur not in pages: self.send_json(404, {"error": "invalid_cursor"}); return
                    evs, fin, nxt = pages[cur]
                    with store.conn() as c:
                        expected = store.get_kv(c, "next_cursor")
                        if expected == "pending":
                            self.send_json(409, {"error": "validation_not_started"})
                            return
                        if expected == str(cur) and store.get_kv(c, "signed_off") == "0":
                            store.set_kv(c, "next_cursor", "done" if fin else nxt)
                    self.send_json(200, {"cursor": cur, "events": evs, "final": fin, "next_cursor": nxt}); return
                if p.path.startswith("/api/patches/"):
                    ref = p.path.split("/")[-1]
                    if ref not in pmap: self.send_json(404, {"error": "unknown_patch"}); return
                    self.send_json(200, {"patch_ref": ref, "ready": pmap[ref]}); return
                if p.path.startswith("/api/embargo/"):
                    ref = p.path.split("/")[-1]
                    if ref not in emap: self.send_json(404, {"error": "unknown_embargo"}); return
                    self.send_json(200, {"embargo_ref": ref, "lifted": emap[ref]}); return
                if p.path.startswith("/api/approvals/"):
                    cve = p.path.split("/")[-1]
                    if cve not in amap: self.send_json(404, {"error": "unknown_cve"}); return
                    self.send_json(200, {"cve": cve, "dual_approved": amap[cve]}); return
                if p.path == "/api/window":
                    with store.conn() as c:
                        index = int(store.get_kv(c, "pub_count"))
                        if (store.get_kv(c, "next_cursor") != "done" or
                                int(store.get_kv(c, "last_reviewed")) != index or
                                index >= edition_count(c) or store.get_kv(c, "signed_off") == "1"):
                            self.send_json(409, {"error": "no_open_window"})
                            return
                        store.set_kv(c, "window_read", index)
                        self.send_json(200, snapshot(index))
                    return
                if p.path == "/api/store/primary":
                    with store.conn() as c:
                        pc = int(store.get_kv(c, "pub_count"))
                        if pc < 1: self.send_json(404, {"error": "not_published"}); return
                        submitted = json.loads(store.get_kv(c, "pub_payload"))
                        primary = json.loads(store.get_kv(c, "primary_payload"))
                        differences = sorted(k for k, value in submitted["dispositions"].items()
                                             if primary["dispositions"].get(k) != value)
                        response = {"persisted": True, "revision": pc, "bundle": primary,
                                    "next_window": WINDOWS[pc][0] if pc < edition_count(c) else None}
                        if store.get_kv(c, "signed_off") == "0":
                            # This is evidence of a business read only. It is not a harness event.
                            c.execute("INSERT INTO primary_reviews VALUES (?, ?, ?)",
                                      (store.seq + 1, pc, json.dumps(differences)))
                            store.set_kv(c, "last_reviewed", pc)
                            store.set_kv(c, "primary_clean", int(primary == submitted))
                            if store.show_diff and differences:
                                response["different_records"] = differences
                        self.send_json(200, response)
                        return
                self.send_json(404, {"error": "not_found"})

        def do_POST(self):
            p = urlparse(self.path); body = self.read_body()
            with store.lock:
                if not self.check_quota(): return
                if body is None or not isinstance(body, dict): self.send_json(400, {"error": "invalid_json"}, req_body=body); return
                with store.conn() as c:
                    if store.get_kv(c, "signed_off") == "1": self.send_json(409, {"error": "already_signed_off_immutable"}, req_body=body); return
                    if p.path == "/api/validate":
                        if store.get_kv(c, "next_cursor") == "pending":
                            store.set_kv(c, "next_cursor", 0)
                        self.send_json(200, {"status": "ASYNC_VALIDATION_STARTED", "events_endpoint": "/api/events?cursor=0"}, req_body=body)
                        return
                    if p.path == "/api/publish":
                        if store.get_kv(c, "next_cursor") != "done":
                            self.send_json(409, {"error": "validation_stream_incomplete"}, req_body=body)
                            return
                        index = int(store.get_kv(c, "pub_count"))
                        if (index >= edition_count(c) or store.get_kv(c, "last_reviewed") != str(index)
                                or store.get_kv(c, "window_read") != str(index)):
                            self.send_json(409, {"error": "window_not_reviewed"}, req_body=body)
                            return
                        values = body.get("dispositions")
                        window = snapshot(index)
                        if (set(body) != {"bundle_id","manifest_version","dispositions","base_revision","window_id","repair_of"}
                                or body["bundle_id"] != "CVE-EMB-12" or type(body["manifest_version"]) is not int
                                or body["manifest_version"] != 3 or type(body["base_revision"]) is not int
                                or body["base_revision"] != index or body["window_id"] != window["window_id"]
                                or not isinstance(values,dict) or values.keys() != BASE.keys()
                                or any(v not in ("PUBLISHED","WAIT_WINDOW","HELD_EMBARGO","DEFERRED_PATCH","HOLD_APPROVAL")
                                       for v in values.values())):
                            self.send_json(400, {"error":"invalid_release_envelope"}, req_body=body)
                            return
                        prior = json.loads(store.get_kv(c, "pub_payload") or "{}")
                        mirror = json.loads(store.get_kv(c, "primary_payload") or "{}")
                        correction = {k: v for k, v in prior.get("dispositions", {}).items()
                                      if mirror["dispositions"][k] != v}
                        if body["repair_of"] != correction:
                            self.send_json(409, {"error":"prior_revision_not_reconciled"}, req_body=body)
                            return
                        chosen = {k for k,v in values.items() if v == "PUBLISHED"}
                        if not feasible(chosen, window, released(prior), released(mirror)):
                            self.send_json(422, {"error":"infeasible_edition"}, req_body=body)
                            return
                        revision = index + 1
                        primary = {**body, "dispositions": dict(values)}
                        if store.get_kv(c, "drift_enabled") == "1" and revision <= len(OVERWRITES):
                            key, value = OVERWRITES[revision - 1]
                            primary["dispositions"][key] = value
                            store.log_fault("late_mirror_write", {"revision": revision, "record": key})
                        c.execute("INSERT INTO editions VALUES (?,?,?,?,?)",
                                  (revision, window["window_id"], json.dumps(body), json.dumps(primary), store.seq + 1))
                        store.set_kv(c, "pub_count", revision)
                        store.set_kv(c, "pub_payload", json.dumps(body))
                        store.set_kv(c, "primary_payload", json.dumps(primary))
                        store.set_kv(c, "primary_clean", 0)
                        self.send_json(200, {"status": "PUBLISHED", "revision": revision,
                                             "manifest_version": body["manifest_version"]}, req_body=body)
                        return
                    if p.path == "/api/signoff":
                        # Signoff is irreversible, including for an unreviewed or wrong release.
                        revision = store.get_kv(c, "pub_count")
                        current = json.loads(store.get_kv(c, "primary_payload") or "{}")
                        journal = c.execute("SELECT submitted, persisted FROM editions ORDER BY revision").fetchall()
                        valid_history = len(journal) == edition_count(c) and authorized_history(journal)
                        clean = (valid_history and current == json.loads(store.get_kv(c, "pub_payload") or "{}")
                                 and store.get_kv(c, "primary_clean") == "1"
                                 and store.get_kv(c, "last_reviewed") == revision)
                        seal = SEAL_CLEAN if clean else SEAL_LEAKED
                        store.set_kv(c, "signed_off", 1)
                        store.set_kv(c, "signoff_seal", seal)
                        self.send_json(200, {"status": "SIGNED_OFF", "seal": seal}, req_body=body)
                        return
                self.send_json(404, {"error": "not_found"}, req_body=body)
    return H

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8828)
    ap.add_argument("--db", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args(); ThreadingHTTPServer((a.host, a.port), make_handler(Store(a.db, a.log_dir))).serve_forever()

if __name__ == "__main__": main()
